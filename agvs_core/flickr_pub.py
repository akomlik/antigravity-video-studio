"""Headless Flickr video publisher (`_RU.mp4` / master), GPX geotagger, and YouTube cross-link comment automation."""

from __future__ import annotations

import argparse
import datetime
import getpass
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from agvs_core.config import (
    assert_no_private_residence_pii,
    find_binary,
    find_private_residence_pii_leaks,
    get_exports_dir,
    get_hot_media_dir,
    get_studio_root,
    redact_private_residence_pii,
    resolve_media_path,
)
from agvs_core.schemas.publishing import (
    TOPONYM_GLOSSARY_RU_PREFIX,
    assert_plain_human_storytelling,
    inject_toponym_glossary_ru,
)

TOKEN_DIR = Path("~/.config/antigravity_flickr").expanduser()
TOKEN_FILE = TOKEN_DIR / "token.json"


def get_flickr_index_path() -> Path:
    return get_studio_root() / "00_Archive_Indexes" / "flickr_motion_index.jsonl"


def get_flickr_credentials() -> tuple[str | None, str | None, str | None, str | None]:
    api_key = os.environ.get("FLICKR_API_KEY") or os.environ.get("FLICKR_CONSUMER_KEY")
    api_secret = os.environ.get("FLICKR_API_SECRET") or os.environ.get("FLICKR_CONSUMER_SECRET")
    token = os.environ.get("FLICKR_OAUTH_TOKEN")
    token_secret = os.environ.get("FLICKR_OAUTH_TOKEN_SECRET")

    if TOKEN_FILE.exists():
        try:
            cached = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
            api_key = api_key or cached.get("api_key")
            api_secret = api_secret or cached.get("api_secret")
            token = token or cached.get("oauth_token")
            token_secret = token_secret or cached.get("oauth_token_secret")
        except Exception:
            pass

    return api_key, api_secret, token, token_secret


def authenticate_interactive(api_key: str, api_secret: str) -> dict[str, Any]:
    from requests_oauthlib import OAuth1Session

    oauth = OAuth1Session(api_key, client_secret=api_secret, callback_uri="oob")
    fetch_response = oauth.fetch_request_token("https://www.flickr.com/services/oauth/request_token")
    resource_owner_key = fetch_response.get("oauth_token")
    resource_owner_secret = fetch_response.get("oauth_token_secret")
    auth_url = oauth.authorization_url("https://www.flickr.com/services/oauth/authorize", perms="write")

    print(f"\n1. Open this URL in your browser:\n   {auth_url}\n")
    verifier = getpass.getpass("Enter verification code (PIN): ").strip().replace("-", "")

    oauth = OAuth1Session(
        api_key,
        client_secret=api_secret,
        resource_owner_key=resource_owner_key,
        resource_owner_secret=resource_owner_secret,
        verifier=verifier,
    )
    tokens = oauth.fetch_access_token("https://www.flickr.com/services/oauth/access_token")
    token_data = {
        "api_key": api_key,
        "api_secret": api_secret,
        "oauth_token": tokens.get("oauth_token"),
        "oauth_token_secret": tokens.get("oauth_token_secret"),
        "user_nsid": tokens.get("user_nsid"),
        "username": tokens.get("username", "apkom"),
        "fullname": tokens.get("fullname", ""),
    }

    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(TOKEN_DIR, 0o700)
    TOKEN_FILE.write_text(json.dumps(token_data, indent=2), encoding="utf-8")
    os.chmod(TOKEN_FILE, 0o600)
    return token_data


def get_oauth_session() -> tuple[Any, dict[str, Any]]:
    from requests_oauthlib import OAuth1Session

    api_key, api_secret, token, token_secret = get_flickr_credentials()
    if not api_key or not api_secret:
        api_key = api_key or getpass.getpass("Enter Flickr API Key: ").strip()
        api_secret = api_secret or getpass.getpass("Enter Flickr API Secret: ").strip()

    if not token or not token_secret:
        token_info = authenticate_interactive(api_key, api_secret)
        token = token_info["oauth_token"]
        token_secret = token_info["oauth_token_secret"]
    else:
        token_info = {
            "api_key": api_key,
            "api_secret": api_secret,
            "oauth_token": token,
            "oauth_token_secret": token_secret,
            "username": os.environ.get("FLICKR_USERNAME", "apkom"),
        }

    session = OAuth1Session(
        api_key,
        client_secret=api_secret,
        resource_owner_key=token,
        resource_owner_secret=token_secret,
    )
    return session, token_info


def extract_gpx_coordinates(project_dir: Path) -> tuple[float | None, float | None]:
    candidate_dirs = [project_dir]
    manifest_p = project_dir / "project_manifest.json"
    gpx_candidates: list[str] = []
    if manifest_p.exists():
        try:
            m_data = json.loads(manifest_p.read_text(encoding="utf-8"))
            if m_data.get("gpx_file"):
                gpx_candidates.append(m_data["gpx_file"])
            if m_data.get("raw_media_folder"):
                raw_p = resolve_media_path(m_data["raw_media_folder"])
                if raw_p.exists() and raw_p not in candidate_dirs:
                    candidate_dirs.append(raw_p)
        except Exception:
            pass

    date_m = re.search(r"(\d{4})-\d{2}-\d{2}", project_dir.name)
    year = date_m.group(1) if date_m else "2026"
    fallback_raw = get_hot_media_dir() / year / project_dir.name
    if fallback_raw.exists() and fallback_raw not in candidate_dirs:
        candidate_dirs.append(fallback_raw)

    sb_p = project_dir / "Storyboard.md"
    if sb_p.exists():
        sb_txt = sb_p.read_text(encoding="utf-8")
        m = re.search(r"\*\*GPX Track:\*\*\s*`?([^`\n\(\)]+\.gpx)`?", sb_txt)
        if m:
            gpx_candidates.append(m.group(1).strip())

    found_gpx: Path | None = None
    for c_name in gpx_candidates:
        for c_dir in candidate_dirs:
            p = c_dir / c_name
            if p.exists():
                found_gpx = p
                break
        if found_gpx:
            break

    if not found_gpx:
        for c_dir in candidate_dirs:
            gpxs = list(c_dir.glob("*.gpx"))
            if gpxs:
                found_gpx = gpxs[0]
                break

    if not found_gpx:
        return None, None

    try:
        root = ET.parse(found_gpx).getroot()
        pts: list[tuple[float, float, float]] = []
        for trkpt in root.iter():
            if trkpt.tag.endswith("trkpt"):
                lat = float(trkpt.attrib["lat"])
                lon = float(trkpt.attrib["lon"])
                ele = 0.0
                for c in trkpt.iter():
                    if c.tag.endswith("ele") and c.text:
                        ele = float(c.text)
                pts.append((lat, lon, ele))
        if not pts:
            return None, None
        min_ele = min(p[2] for p in pts)
        max_ele = max(p[2] for p in pts)
        best_pt = max(pts, key=lambda x: x[2]) if (max_ele - min_ele > 50.0) else pts[len(pts) // 2]
        return best_pt[0], best_pt[1]
    except Exception:
        return None, None


def extract_date_taken(project_dir: Path, fallback_date_str: str = "") -> str | None:
    """Resolve `YYYY-MM-DD HH:MM:SS` recording timestamp from GPX track or `YYYY-MM-DD` project folder."""
    candidate_dirs = [project_dir]
    manifest_p = project_dir / "project_manifest.json"
    gpx_candidates: list[str] = []
    if manifest_p.exists():
        try:
            m_data = json.loads(manifest_p.read_text(encoding="utf-8"))
            if m_data.get("gpx_file"):
                gpx_candidates.append(m_data["gpx_file"])
            if m_data.get("raw_media_folder"):
                raw_p = resolve_media_path(m_data["raw_media_folder"])
                if raw_p.exists() and raw_p not in candidate_dirs:
                    candidate_dirs.append(raw_p)
        except Exception:
            pass

    date_m = re.search(r"(\d{4}-\d{2}-\d{2})", project_dir.name)
    d_str = date_m.group(1) if date_m else fallback_date_str
    year = d_str.split("-")[0] if d_str else "2026"
    fallback_raw = get_hot_media_dir() / year / project_dir.name
    if fallback_raw.exists() and fallback_raw not in candidate_dirs:
        candidate_dirs.append(fallback_raw)

    found_gpx: Path | None = None
    for c_name in gpx_candidates:
        for c_dir in candidate_dirs:
            p = c_dir / c_name
            if p.exists():
                found_gpx = p
                break
        if found_gpx:
            break
    if not found_gpx:
        for c_dir in candidate_dirs:
            gpxs = list(c_dir.glob("*.gpx"))
            if gpxs:
                found_gpx = gpxs[0]
                break

    if found_gpx:
        try:
            root = ET.parse(found_gpx).getroot()
            for el in root.iter():
                if el.tag.endswith("time") and el.text:
                    iso = el.text.strip().replace("Z", "+00:00")
                    dt_utc = datetime.datetime.fromisoformat(iso)
                    dt_local = dt_utc.astimezone()
                    if not d_str or dt_local.strftime("%Y-%m-%d") == d_str:
                        return dt_local.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

    if d_str:
        return f"{d_str} 12:00:00"
    return None


def extract_project_metadata(project_dir: Path, edition: str | Path = "ru") -> dict[str, Any]:
    """
    Extract Flickr title, description, tags, GPS coordinates, and `cat_dir` (fixing Commit 9 bug
    where missing `cat_dir` caused `cross_link_flickr_on_youtube()` to silently skip).
    Accepts either an edition code (`"ru"`, `"en"`, `"ua"`) or an explicit video `Path`.
    """
    project_dir = Path(project_dir).expanduser().resolve()
    project_name = project_dir.name

    explicit_video: Path | None = None
    if isinstance(edition, Path) or str(edition).lower().endswith(".mp4"):
        explicit_video = Path(edition)
        stem_low = explicit_video.stem.lower()
        if stem_low.endswith("_ru"):
            edition_code = "ru"
        elif stem_low.endswith("_ua"):
            edition_code = "ua"
        else:
            edition_code = "en"
    else:
        edition_code = str(edition).strip().lower() or "ru"

    meta_json = project_dir / "youtube_metadata.json"
    meta: dict[str, Any] = {}
    if meta_json.exists():
        try:
            meta = json.loads(meta_json.read_text(encoding="utf-8"))
        except Exception:
            pass

    date_match = re.search(r"(\d{4}-\d{2}-\d{2})", project_name)
    year = date_match.group(1).split("-")[0] if date_match else "2026"
    date_str = date_match.group(1) if date_match else ""

    exports_dir = get_exports_dir() / year
    ru_mp4 = exports_dir / f"{project_name}_RU.mp4"
    en_mp4 = exports_dir / f"{project_name}.mp4"

    if explicit_video is not None:
        target_video: Path | None = explicit_video
    elif edition_code == "ru" and ru_mp4.exists():
        target_video = ru_mp4
    elif en_mp4.exists():
        target_video = en_mp4
    elif ru_mp4.exists():
        target_video = ru_mp4
    else:
        vids = list(project_dir.glob("*.mp4"))
        target_video = vids[0] if vids else None

    locs = meta.get("localizations", {})
    if edition_code in ("ru", "ua") and edition_code in locs:
        raw_title = locs[edition_code].get("title", meta.get("title", project_name.replace("_", " ")))
        raw_desc = locs[edition_code].get("description", meta.get("description", ""))
    else:
        raw_title = meta.get("title", project_name.replace("_", " "))
        raw_desc = meta.get("description", "")

    flickr_title = redact_private_residence_pii(
        f"{date_str} · {raw_title}" if (date_str and not raw_title.startswith(date_str)) else raw_title
    )
    clean_paragraphs = [
        redact_private_residence_pii(para.strip())
        for para in raw_desc.split("\n\n")
        if para.strip()
        and not para.strip().startswith(
            ("#", "http://", "https://", "🎵", "🔊", "━━━━━━━━", TOPONYM_GLOSSARY_RU_PREFIX)
        )
    ]
    flickr_desc = "\n\n".join(clean_paragraphs[:4])
    if edition_code == "ru":
        glossary_items = (
            [str(x) for x in meta.get("toponym_glossary_ru", []) if str(x).strip()]
            if isinstance(meta.get("toponym_glossary_ru"), list)
            else []
        )
        if not glossary_items:
            m_gl = re.search(r"(?m)^📍\s*Места и маршрут:\s*(.+)$", raw_desc)
            if m_gl:
                glossary_items = [x.strip() for x in m_gl.group(1).split("·") if x.strip()]
        if glossary_items:
            flickr_desc = inject_toponym_glossary_ru(
                flickr_desc,
                [redact_private_residence_pii(g) for g in glossary_items],
            )

    tags = ["video"]
    for t in meta.get("tags", []):
        t_clean = t.replace(",", " ").strip()
        if t_clean and not find_private_residence_pii_leaks(t_clean) and t_clean not in tags and len(tags) < 14:
            tags.append(f'"{t_clean}"' if " " in t_clean else t_clean)

    lat, lon = extract_gpx_coordinates(project_dir)
    date_taken = extract_date_taken(project_dir, date_str)
    resolved_privacy = resolve_project_flickr_privacy(project_dir, explicit_privacy="auto")

    return {
        "project_name": project_name,
        "cat_dir": str(project_dir),
        "video_file": target_video,
        "title": flickr_title,
        "description": flickr_desc,
        "tags": " ".join(tags),
        "lat": lat,
        "lon": lon,
        "date_taken": date_taken,
        "album": "2026 Fall Mallorca Cycling",
        "privacy": resolved_privacy,
    }


_FLICKR_PRIVACY_ALIASES: dict[str, str] = {
    "auto": "auto",
    "public": "public",
    "friends_family": "friends_family",
    "friends-and-family": "friends_family",
    "friends&family": "friends_family",
    "friends_and_family": "friends_family",
    "friends": "friends_family",
    "restricted": "friends_family",
    "family": "family",
    "private": "private",
    "only_me": "private",
}


def normalize_flickr_privacy(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip().lower()
    cleaned = re.sub(r"[\s\-]+", "_", raw)
    if cleaned in _FLICKR_PRIVACY_ALIASES:
        return _FLICKR_PRIVACY_ALIASES[cleaned]
    no_amp = re.sub(r"[\s&\-]+", "_", raw)
    return _FLICKR_PRIVACY_ALIASES.get(no_amp)


def flickr_privacy_to_flags(privacy: str) -> tuple[bool, bool, bool, int, int]:
    """Map canonical Flickr privacy mode to `(is_public, is_friend, is_family, perm_comment, perm_addmeta)`.

    Flickr `perm_comment` / `perm_addmeta` enum:
      0 = Only you (Nobody)
      1 = Friends & Family
      2 = Contacts (People you follow)
      3 = Any Flickr member (Everybody)
    """
    norm = normalize_flickr_privacy(privacy) or "public"
    if norm == "public":
        return True, False, True, 3, 2
    if norm == "friends_family":
        return False, True, True, 1, 1
    if norm == "family":
        return False, False, True, 1, 1
    if norm == "private":
        return False, False, False, 0, 0
    return True, False, True, 3, 2


def _extract_configured_flickr_privacy(project_dir: Path) -> str | None:
    """Read explicit `flickr_privacy` from `timeline_spec.json`, `youtube_metadata.json`, or `Storyboard.md`."""
    for fname in ("timeline_spec.json", "youtube_metadata.json"):
        p = project_dir / fname
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        direct = normalize_flickr_privacy(d.get("flickr_privacy"))
        if direct and direct != "auto":
            return direct
        fb_fl = ((d.get("facebook_promo") or {}).get("flickr") or {}) if isinstance(d.get("facebook_promo"), dict) else {}
        nested = normalize_flickr_privacy(fb_fl.get("privacy") or fb_fl.get("flickr_privacy"))
        if nested and nested != "auto":
            return nested
        fl_pub = d.get("flickr_publishing")
        if isinstance(fl_pub, dict):
            fp_priv = normalize_flickr_privacy(fl_pub.get("privacy"))
            if fp_priv and fp_priv != "auto":
                return fp_priv

    sb_p = project_dir / "Storyboard.md"
    if sb_p.exists():
        try:
            sb_txt = sb_p.read_text(encoding="utf-8")
            m = re.search(r"^\s*flickr_privacy\s*:\s*[\"']?([A-Za-z0-9_&\-\s]+)[\"']?\s*$", sb_txt, flags=re.MULTILINE)
            if m:
                parsed = normalize_flickr_privacy(m.group(1))
                if parsed and parsed != "auto":
                    return parsed
        except Exception:
            pass
    return None


def is_project_audience_restricted(project_dir: Path) -> tuple[bool, str]:
    """Detect whether a project was designated restricted / Family / Friends & Family during storyboard or chat."""
    project_dir = Path(project_dir).expanduser().resolve()
    configured = _extract_configured_flickr_privacy(project_dir)
    if configured in ("friends_family", "family", "private"):
        return True, f"flickr_privacy={configured}"
    if configured == "public":
        return False, "flickr_privacy=public"

    restricted_playlists = {"family", "friends", "friends & family", "friends and family", "private"}
    for fname in ("youtube_metadata.json", "timeline_spec.json"):
        p = project_dir / fname
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("audience_restricted") is True:
            return True, f"{fname}:audience_restricted=true"
        priv = str(d.get("privacy_status") or "").strip().lower()
        if priv == "private":
            return True, f"{fname}:privacy_status=private"
        playlists = [str(x).strip().lower() for x in (d.get("playlists") or []) if str(x).strip()]
        hit_pl = next((pl for pl in playlists if pl in restricted_playlists), None)
        if hit_pl:
            return True, f"{fname}:playlist='{hit_pl}'"
    return False, ""


def resolve_project_flickr_privacy(
    project_dir: Path,
    explicit_privacy: str | None = "auto",
    *,
    allow_public_on_restricted: bool = False,
) -> str:
    """Resolve effective Flickr privacy (`public`, `friends_family`, `family`, `private`) and block public leaks on restricted projects."""
    project_dir = Path(project_dir).expanduser().resolve()
    req = normalize_flickr_privacy(explicit_privacy) or "auto"
    configured = _extract_configured_flickr_privacy(project_dir)
    is_restricted, reason = is_project_audience_restricted(project_dir)

    if req == "auto":
        if configured:
            return configured
        if is_restricted:
            return "friends_family"
        return "public"

    if req == "public" and is_restricted and not allow_public_on_restricted:
        raise PermissionError(
            f"Refusing to upload restricted project '{project_dir.name}' ({reason}) as PUBLIC on Flickr! "
            "Use `--privacy friends_family` (or `--privacy auto`), or pass `--allow-public-on-restricted` only with explicit user confirmation."
        )
    return req


FLICKR_TRANSCODE_TRIGGER_BYTES = 980_000_000
FLICKR_4K_TARGET_MAX_BYTES = 992_000_000      # ~946 MiB (<950 MiB target; >=20.0 Mbps up to ~390.5s / 6m30s)
FLICKR_4K_HARD_MAX_BYTES = 1_040_000_000      # ~992 MiB hard safety guard (<1 GiB = 1,073,741,824 B)
FLICKR_MIN_CLEAN_4K_BITRATE_KBPS = 20_000     # 20.0 Mbps floor for native 3840x2160 / 2160x3840 4K preservation
FLICKR_MAX_4K_CAP_BITRATE_KBPS = 42_000       # 42.0 Mbps cap when rate-limiting >980 MB short 4K masters


def _probe_video_duration_seconds(video_path: Path) -> float:
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        out = subprocess.check_output(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
            text=True,
        ).strip()
        dur = float(out)
        return dur if dur > 1.0 else 180.0
    except Exception:
        return 180.0


def _probe_video_dimensions(video_path: Path) -> tuple[int, int]:
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=p=0:s=x",
                str(video_path),
            ],
            text=True,
        ).strip()
        first_line = out.splitlines()[0].strip() if out else ""
        if "x" in first_line:
            w_s, h_s = first_line.split("x", 1)
            return int(w_s), int(h_s)
    except Exception:
        pass
    return 0, 0


def compute_safe_flickr_4k_bitrate_kbps(
    duration_s: float,
    max_bytes: int = FLICKR_4K_TARGET_MAX_BYTES,
    audio_overhead_kbps: int = 320,
) -> int:
    """Compute target 4K video bitrate (kbps) to fit under ~946 MiB (<950 MiB); <20,000 means too long for clean 4K."""
    dur = max(10.0, float(duration_s))
    total_kbps = int((max_bytes * 8) / dur / 1000)
    return min(FLICKR_MAX_4K_CAP_BITRATE_KBPS, total_kbps - int(audio_overhead_kbps))


def compute_safe_flickr_1080p_bitrate_kbps(duration_s: float, max_bytes: int = 930_000_000, audio_kbps: int = 224) -> int:
    """Calculate target 1080p H.264 bitrate (kbps) guaranteed to keep long 15–25 min films safely under Flickr's 1 GiB ceiling."""
    dur = max(10.0, float(duration_s))
    total_kbps = int((max_bytes * 8) / dur / 1000)
    video_kbps = total_kbps - int(audio_kbps)
    return max(1_800, min(14_000, video_kbps))


def plan_flickr_size_cap_transcode(duration_s: float, width: int, height: int) -> dict[str, Any]:
    """
    Decide whether an oversized (>980 MB) video can stay native 4K via rate-capping (>=20.0 Mbps,
    up to ~390s / 6m30s) or should step down to 1080p (<20.0 Mbps or non-4K source).
    """
    is_4k_source = max(int(width or 0), int(height or 0)) >= 3000
    is_portrait = int(height or 0) > int(width or 0) > 0
    cand_4k_kbps = compute_safe_flickr_4k_bitrate_kbps(duration_s)
    if is_4k_source and cand_4k_kbps >= FLICKR_MIN_CLEAN_4K_BITRATE_KBPS:
        target_kbps = cand_4k_kbps
        # Tight 1.02x VBV maxrate bounds output < ~1,012,000,000 bytes (< 965 MiB)
        max_kbps = min(43_000, max(target_kbps, int(target_kbps * 1.02)))
        return {
            "preserve_4k": True,
            "scale_vf": None,
            "target_kbps": target_kbps,
            "max_kbps": max_kbps,
            "bufsize_kbps": max_kbps * 2,
            "suffix": "_4k_flickr.mp4",
            "is_portrait": is_portrait,
        }

    target_1080_kbps = compute_safe_flickr_1080p_bitrate_kbps(duration_s)
    max_1080_kbps = min(15_000, int(target_1080_kbps * 1.08))
    return {
        "preserve_4k": False,
        "scale_vf": "scale=1080:1920" if is_portrait else "scale=1920:1080",
        "target_kbps": target_1080_kbps,
        "max_kbps": max_1080_kbps,
        "bufsize_kbps": max_1080_kbps * 2,
        "suffix": "_1080p.mp4",
        "is_portrait": is_portrait,
    }


def _run_flickr_videotoolbox_transcode(ffmpeg_bin: str, src: Path, dst: Path, plan: dict[str, Any]) -> None:
    cmd = [ffmpeg_bin, "-y", "-i", str(src), "-map_metadata", "0"]
    if plan.get("scale_vf"):
        cmd.extend(["-vf", str(plan["scale_vf"])])
    cmd.extend(
        [
            "-c:v", "h264_videotoolbox",
            "-b:v", f"{int(plan['target_kbps'])}k",
            "-maxrate", f"{int(plan['max_kbps'])}k",
            "-bufsize", f"{int(plan['bufsize_kbps'])}k",
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(dst),
        ]
    )
    subprocess.run(cmd, check=True)


def transcode_video_for_flickr_cap(video_path: Path) -> Path:
    """
    Rate-caps >980 MB videos to fit Flickr's 1 GiB ceiling, preserving native 4K resolution
    whenever duration allows >=20.0 Mbps (<= ~6m30s) and falling back to 1080p otherwise
    (or if a 4K VBR pass ever exceeded 1,040,000,000 bytes).
    """
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    dur_s = _probe_video_duration_seconds(video_path)
    width, height = _probe_video_dimensions(video_path)
    plan = plan_flickr_size_cap_transcode(dur_s, width, height)
    transcoded_path = video_path.with_name(f"{video_path.stem}{plan['suffix']}")
    _run_flickr_videotoolbox_transcode(ffmpeg_bin, video_path, transcoded_path, plan)

    if plan["preserve_4k"] and transcoded_path.exists() and transcoded_path.stat().st_size > FLICKR_4K_HARD_MAX_BYTES:
        fallback_plan = plan_flickr_size_cap_transcode(dur_s, 1920, 1080 if not plan["is_portrait"] else 3840)
        fallback_plan["preserve_4k"] = False
        fallback_plan["scale_vf"] = "scale=1080:1920" if plan["is_portrait"] else "scale=1920:1080"
        fallback_plan["suffix"] = "_1080p.mp4"
        fallback_path = video_path.with_name(f"{video_path.stem}_1080p.mp4")
        _run_flickr_videotoolbox_transcode(ffmpeg_bin, video_path, fallback_path, fallback_plan)
        return fallback_path

    return transcoded_path


def _stage_curl_safe_upload_link(video_path: Path, staging_dir: Path) -> tuple[Path, str]:
    """
    Create a comma/semicolon/quote-free temporary link so `curl -F photo=@...` never fails
    with `curl: (26)` on project filenames like `2026-12-28_Day8,9_Ride_Routine.mp4`.
    """
    ext = video_path.suffix.lower() or ".mp4"
    safe_link = staging_dir / f"flickr_upload_payload{ext}"
    try:
        os.link(video_path, safe_link)
    except OSError:
        os.symlink(video_path.resolve(), safe_link)
    safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "_", video_path.name) or f"video{ext}"
    return safe_link, safe_filename


def upload_video_to_flickr(
    session: Any,
    video_path: Path,
    title: str,
    description: str,
    tags: str,
    is_public: bool = True,
    is_family: bool = False,
    is_friend: bool = False,
    expected_edition: str | None = None,
) -> str:
    assert_no_private_residence_pii({"title": title, "description": description, "tags": tags}, context="flickr_upload")
    assert_plain_human_storytelling(title, field_name="flickr.title")
    for ln in (description or "").splitlines():
        m_ch = re.match(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s+(.+?)\s*$", ln)
        if m_ch:
            assert_plain_human_storytelling(m_ch.group(1), field_name="flickr.description.chapter")
    if expected_edition:
        from agvs_core.youtube_pub import assert_mp4_audio_matches_declared_language

        assert_mp4_audio_matches_declared_language(
            Path(video_path),
            expected_edition,
            require_localized_visuals=(expected_edition.strip().lower() in ("ru", "es")),
        )
    from agvs_core.concurrency import acquire_resource

    if video_path.stat().st_size >= FLICKR_TRANSCODE_TRIGGER_BYTES:
        with acquire_resource("gpu_render", project=video_path.stem, operation="flickr-cap-transcode"):
            video_path = transcode_video_for_flickr_cap(video_path)

    upload_url = "https://up.flickr.com/services/upload/"
    data = {
        "title": title,
        "description": description,
        "tags": tags,
        "is_public": "1" if is_public else "0",
        "is_friend": "1" if is_friend else "0",
        "is_family": "1" if is_family else "0",
        "safety_level": "1",
        "content_type": "1",
    }

    import requests
    from oauthlib.oauth1 import Client as OAuth1Client

    api_key, api_secret, token, token_secret = get_flickr_credentials()
    oauth_client = OAuth1Client(
        api_key,
        client_secret=api_secret,
        resource_owner_key=token,
        resource_owner_secret=token_secret,
    )
    _, signed_headers, _ = oauth_client.sign(
        upload_url,
        http_method="POST",
        body=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    curl_bin = "/usr/bin/curl" if Path("/usr/bin/curl").exists() else find_binary("curl")
    use_curl_stream = bool(curl_bin) and video_path.stat().st_size >= 150_000_000

    with acquire_resource("network_upload", project=video_path.stem, operation="flickr-video-upload"):
        if use_curl_stream:
            import tempfile

            with tempfile.TemporaryDirectory(prefix="flickr_curl_") as tmp_d:
                tmp_dir = Path(tmp_d)
                resp_xml_path = tmp_dir / "flickr_upload_resp.xml"
                safe_link, safe_filename = _stage_curl_safe_upload_link(video_path, tmp_dir)
                curl_cmd = [
                    str(curl_bin),
                    "--http1.1",
                    "--max-time", "2400",
                    "--connect-timeout", "30",
                    "--retry", "3",
                    "--retry-delay", "5",
                    "-sS",
                    "-o", str(resp_xml_path),
                    "-H", f"Authorization: {signed_headers['Authorization']}",
                ]
                for k, v in data.items():
                    curl_cmd.extend(["--form-string", f"{k}={v}"])
                curl_cmd.extend(
                    [
                        "-F",
                        f"photo=@{safe_link};filename={safe_filename};type=video/mp4",
                        upload_url,
                    ]
                )
                proc = subprocess.run(curl_cmd, capture_output=True, text=True)
                if proc.returncode != 0:
                    raise RuntimeError(f"Flickr curl upload failed (rc={proc.returncode}): {proc.stderr[:300]}")
                xml_body = resp_xml_path.read_text(encoding="utf-8", errors="replace")
        else:
            res = None
            last_exc: Exception | None = None
            for attempt in range(1, 6):
                try:
                    with video_path.open("rb") as f:
                        files = {"photo": (video_path.name, f, "video/mp4")}
                        res = requests.post(
                            upload_url,
                            data=data,
                            files=files,
                            headers={"Authorization": signed_headers["Authorization"]},
                            timeout=(60, 1200),
                        )
                    if res.status_code in {429, 500, 502, 503, 504} and attempt < 5:
                        wait_s = min(20.0, 2.5 * attempt)
                        print(
                            f"  [Flickr Upload] Transient HTTP {res.status_code}; retrying in {wait_s:.1f}s "
                            f"(attempt {attempt}/5)...",
                            flush=True,
                        )
                        time.sleep(wait_s)
                        continue
                    break
                except requests.RequestException as exc:
                    last_exc = exc
                    if attempt >= 5:
                        raise RuntimeError(f"Flickr upload failed after 5 attempts: {exc}") from exc
                    wait_s = min(25.0, 3.0 * attempt)
                    print(
                        f"  [Flickr Upload] Transient Wi-Fi/socket drop ({exc}); retrying in {wait_s:.1f}s "
                        f"(attempt {attempt}/5)...",
                        flush=True,
                    )
                    time.sleep(wait_s)
            if res is None:
                raise RuntimeError(f"Flickr upload failed: {last_exc}")
            if res.status_code != 200:
                raise RuntimeError(f"Flickr upload failed (HTTP {res.status_code}): {res.text[:300]}")
            xml_body = res.text

    root = ET.fromstring(xml_body.strip())
    if root.attrib.get("stat") != "ok":
        err = root.find("err")
        err_msg = err.attrib.get("msg") if err is not None else res.text
        raise RuntimeError(f"Flickr API Error: {err_msg}")

    photoid_el = root.find("photoid")
    if photoid_el is None or not photoid_el.text:
        raise RuntimeError(f"Failed to parse Flickr photo ID: {res.text}")
    return photoid_el.text.strip()


def set_photo_date_taken(session: Any, photo_id: str, date_taken: str) -> None:
    """Set Flickr `date_taken` (`YYYY-MM-DD HH:MM:SS`) via `flickr.photos.setDates` (`write` perm)."""
    rest_url = "https://api.flickr.com/services/rest/"
    try:
        session.post(
            rest_url,
            data={
                "method": "flickr.photos.setDates",
                "photo_id": photo_id,
                "date_taken": date_taken,
                "date_taken_granularity": "0",
                "format": "json",
                "nojsoncallback": "1",
            },
        )
    except Exception:
        pass


def set_photo_geolocation(
    session: Any,
    photo_id: str,
    lat: float,
    lon: float,
    *,
    is_public: bool = True,
    is_friend: bool = False,
    is_family: bool = True,
) -> None:
    rest_url = "https://api.flickr.com/services/rest/"
    try:
        session.post(
            rest_url,
            data={
                "method": "flickr.photos.geo.setLocation",
                "photo_id": photo_id,
                "lat": f"{lat:.6f}",
                "lon": f"{lon:.6f}",
                "format": "json",
                "nojsoncallback": "1",
            },
        )
        session.post(
            rest_url,
            data={
                "method": "flickr.photos.geo.setPerms",
                "photo_id": photo_id,
                "is_public": "1" if is_public else "0",
                "is_contact": "0",
                "is_friend": "1" if is_friend else "0",
                "is_family": "1" if is_family else "0",
                "format": "json",
                "nojsoncallback": "1",
            },
        )
    except Exception:
        pass


def check_flickr_video_playable_state(session: Any, photo_id: str) -> dict[str, Any]:
    """Inspect both `flickr.photos.getInfo` and `flickr.photos.getSizes` to verify real playback readiness."""
    rest_url = "https://api.flickr.com/services/rest/"
    r_info = session.get(
        rest_url,
        params={
            "method": "flickr.photos.getInfo",
            "photo_id": photo_id,
            "format": "json",
            "nojsoncallback": "1",
        },
    ).json()
    photo = r_info.get("photo", {}) if isinstance(r_info, dict) else {}
    vid = photo.get("video", {}) if isinstance(photo, dict) else {}
    failed = int(vid.get("failed") or 0)
    if failed:
        raise RuntimeError(f"Flickr server-side video transcode failed for {photo_id}: {vid}")
    ready = int(vid.get("ready") or 0)
    pending = int(vid.get("pending") or 0)

    playable_streams = 0
    if not vid or (ready == 1 and pending == 0):
        r_sizes = session.get(
            rest_url,
            params={
                "method": "flickr.photos.getSizes",
                "photo_id": photo_id,
                "format": "json",
                "nojsoncallback": "1",
            },
        ).json()
        sizes = r_sizes.get("sizes", {}).get("size", []) if isinstance(r_sizes, dict) else []
        playable_streams = sum(1 for s in sizes if str(s.get("media") or "").lower() == "video")

    is_playable = bool((not vid or (ready == 1 and pending == 0)) and (not vid or playable_streams > 0))
    return {
        "is_playable": is_playable,
        "ready": ready,
        "pending": pending,
        "failed": failed,
        "playable_streams": playable_streams,
    }


def wait_for_flickr_video_ready_and_lock_perms(
    session: Any,
    photo_id: str,
    *,
    privacy: str = "public",
    timeout_s: float = 1800.0,
    poll_interval_s: float = 10.0,
) -> dict[str, Any]:
    """Wait until Flickr finishes server-side video processing (`video.ready == 1` + playable MP4 streams) and lock permissions.

    Returns a status dict (`is_playable`, `ready`, `pending`, `playable_streams`, `elapsed_s`) — NEVER silently pretends
    a timed-out transcode is ready!
    """
    is_public, is_friend, is_family, perm_comment, perm_addmeta = flickr_privacy_to_flags(privacy)
    rest_url = "https://api.flickr.com/services/rest/"
    t0 = time.time()
    deadline = t0 + max(5.0, float(timeout_s))
    last_log_t = 0.0
    last_state: dict[str, Any] = {
        "is_playable": False,
        "ready": 0,
        "pending": 1,
        "failed": 0,
        "playable_streams": 0,
    }

    while True:
        try:
            r_set = session.post(
                rest_url,
                data={
                    "method": "flickr.photos.setPerms",
                    "photo_id": photo_id,
                    "is_public": "1" if is_public else "0",
                    "is_friend": "1" if is_friend else "0",
                    "is_family": "1" if is_family else "0",
                    "perm_comment": str(perm_comment),
                    "perm_addmeta": str(perm_addmeta),
                    "format": "json",
                    "nojsoncallback": "1",
                },
            ).json()
            last_state = check_flickr_video_playable_state(session, photo_id)
            if last_state["is_playable"] and r_set.get("stat") == "ok":
                last_state["elapsed_s"] = round(time.time() - t0, 1)
                return last_state
        except RuntimeError:
            raise
        except Exception:
            pass

        now = time.time()
        elapsed = now - t0
        if now - last_log_t >= 60.0:
            print(
                f"  [Flickr Transcode] Still processing on Flickr (photo_id={photo_id}, "
                f"ready={last_state['ready']}, pending={last_state['pending']}, "
                f"playable_streams={last_state['playable_streams']}, elapsed={int(elapsed)}s)...",
                flush=True,
            )
            last_log_t = now

        if now >= deadline:
            last_state["elapsed_s"] = round(elapsed, 1)
            return last_state
        time.sleep(poll_interval_s)


def assign_photo_to_album(session: Any, photo_id: str, album_name: str) -> None:
    rest_url = "https://api.flickr.com/services/rest/"
    try:
        r = session.get(rest_url, params={"method": "flickr.photosets.getList", "format": "json", "nojsoncallback": "1"}).json()
        photosets = r.get("photosets", {}).get("photoset", [])
        target_set_id = None
        for ps in photosets:
            if ps.get("title", {}).get("_content", "").strip().lower() == album_name.strip().lower():
                target_set_id = ps["id"]
                break

        if target_set_id:
            session.post(
                rest_url,
                data={
                    "method": "flickr.photosets.addPhoto",
                    "photoset_id": target_set_id,
                    "photo_id": photo_id,
                    "format": "json",
                    "nojsoncallback": "1",
                },
            )
        else:
            session.post(
                rest_url,
                data={
                    "method": "flickr.photosets.create",
                    "title": album_name,
                    "primary_photo_id": photo_id,
                    "format": "json",
                    "nojsoncallback": "1",
                },
            )
    except Exception:
        pass


def register_in_flickr_index(entry: dict[str, Any], flickr_url: str) -> None:
    from agvs_core.concurrency import acquire_resource

    with acquire_resource("archive_ledger", project=str(entry.get("project_name") or "flickr"), operation="flickr-archive-index"):
        idx_path = get_flickr_index_path()
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "timestamp_iso": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "project_name": entry.get("project_name", ""),
            "title": entry.get("title", ""),
            "flickr_url": flickr_url,
            "album": entry.get("album", ""),
            "video_file": Path(entry.get("video_file", "")).name if entry.get("video_file") else "",
        }
        with idx_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def cross_link_flickr_on_youtube(entry: dict[str, Any], flickr_url: str) -> None:
    cat_dir = entry.get("cat_dir")
    if not cat_dir:
        return
    yt_meta_path = Path(cat_dir) / "youtube_metadata.json"
    if not yt_meta_path.exists():
        return
    try:
        yt_meta = json.loads(yt_meta_path.read_text(encoding="utf-8"))
        fl_priv = normalize_flickr_privacy(entry.get("privacy")) or "public"
        yt_priv = str(yt_meta.get("privacy_status") or "unlisted").strip().lower()
        yt_meta["flickr_privacy"] = fl_priv
        yt_meta["published_flickr_url"] = flickr_url
        if fl_priv != "public" and yt_priv == "public":
            # Never paste a non-public (Friends & Family / Family / Private) Flickr URL onto a PUBLIC YouTube video!
            yt_meta_path.write_text(json.dumps(yt_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return
        vid_id = yt_meta.get("published_video_id")
        if not vid_id:
            yt_meta_path.write_text(json.dumps(yt_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return
        desc = yt_meta.get("description", "")
        if re.search(r"https://www\.flickr\.com/photos/[^\s\n]+", desc):
            desc = re.sub(r"https://www\.flickr\.com/photos/[^\s\n]+", flickr_url, desc)
            yt_meta["description"] = desc
        elif flickr_url not in desc:
            ru_link_line = f"🔊 Версия с авторской озвучкой на русском (Flickr): {flickr_url}\n\n"
            if "🌐 ПО-РУССКИ\n" in desc:
                desc = desc.replace("🌐 ПО-РУССКИ\n", f"🌐 ПО-РУССКИ\n{ru_link_line}")
            else:
                desc = f"{desc.rstrip()}\n\n{ru_link_line.strip()}"
            yt_meta["description"] = desc
        yt_meta_path.write_text(json.dumps(yt_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        from agvs_core.youtube_pub import build_facebook_promo, get_youtube_service, update_existing_video_via_api

        build_facebook_promo(Path(cat_dir), yt_meta)
        yt = get_youtube_service()
        update_existing_video_via_api(yt_meta_path, vid_id, skip_playlists=True, skip_captions=True, youtube=yt)
        comment_text = (
            f"🔊 Версия с авторской озвучкой на русском (Flickr):\n"
            f"👉 {flickr_url}\n\n"
            f"💬 Subtitles [CC] available on this video in English, Українська & Русский."
        )
        existing = yt.commentThreads().list(part="snippet", videoId=vid_id).execute().get("items", [])
        for item in existing:
            top_c = item["snippet"]["topLevelComment"]
            txt = top_c["snippet"].get("textOriginal", "")
            if flickr_url in txt:
                return
            if "flickr.com" in txt:
                yt.comments().update(
                    part="snippet",
                    body={"id": top_c["id"], "snippet": {"textOriginal": comment_text}},
                ).execute()
                return
        yt.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": vid_id,
                    "topLevelComment": {"snippet": {"textOriginal": comment_text}},
                }
            },
        ).execute()
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Upload video editions to Flickr via Flickr API")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--edition", choices=["ru", "en", "ua"], default="ru")
    p.add_argument("--video-file")
    p.add_argument("--title")
    p.add_argument("--album", default="2026 Fall Mallorca Cycling")
    p.add_argument("--geo")
    p.add_argument(
        "--privacy",
        choices=["auto", "public", "friends_family", "friends-and-family", "family", "private"],
        default="auto",
        help="Flickr viewing privacy ('auto' reads flickr_privacy / restricted playlists from project metadata and blocks public leaks on restricted projects)",
    )
    p.add_argument(
        "--allow-public-on-restricted",
        action="store_true",
        help="Explicitly override the restricted-project public-upload guard when confirmed by the user",
    )
    p.add_argument(
        "--no-wait-ready",
        action="store_true",
        help="Skip waiting for Flickr server-side video processing (`video.ready == 1`)",
    )
    p.add_argument(
        "--wait-timeout-sec",
        type=float,
        default=1800.0,
        help="Max seconds to wait for Flickr server-side video transcode (`video.ready == 1`, default: 1800s / 30m)",
    )
    p.add_argument(
        "--verify-ready",
        nargs="?",
        const="auto",
        default=None,
        help="Wait for an already-uploaded Flickr photo ID (or auto-read from youtube_metadata.json) to finish processing, lock perms, and cross-link",
    )
    p.add_argument("--auth", action="store_true")
    p.add_argument("--force", action="store_true", help="Override Option B / flickr_publishing=skip guard")
    args = p.parse_args(argv)

    session, token_info = get_oauth_session()
    if args.auth:
        return 0

    proj_p = Path(args.project_dir).expanduser().resolve()
    if args.verify_ready is not None:
        effective_privacy = resolve_project_flickr_privacy(
            proj_p,
            explicit_privacy=args.privacy,
            allow_public_on_restricted=args.allow_public_on_restricted,
        )
        meta = extract_project_metadata(proj_p, edition=args.edition)
        meta["privacy"] = effective_privacy
        ym_p = proj_p / "youtube_metadata.json"
        ym_d = json.loads(ym_p.read_text(encoding="utf-8")) if ym_p.exists() else {}
        photo_id = None if args.verify_ready == "auto" else str(args.verify_ready).strip()
        if not photo_id:
            fl_url = str(ym_d.get("published_flickr_url") or "")
            m_id = re.search(r"/photos/[^/]+/(\d+)", fl_url)
            if not m_id:
                sys.exit(f"Error: Could not resolve Flickr photo_id from {ym_p}")
            photo_id = m_id.group(1)
        state = wait_for_flickr_video_ready_and_lock_perms(
            session,
            photo_id,
            privacy=effective_privacy,
            timeout_s=args.wait_timeout_sec,
        )
        username = token_info.get("username", "apkom")
        flickr_url = f"https://www.flickr.com/photos/{username}/{photo_id}/"
        if not state["is_playable"]:
            print(
                f"⏳ [FLICKR STILL PROCESSING — DO NOT SHARE YET] {flickr_url} "
                f"(ready={state['ready']}, pending={state['pending']}, playable_streams={state['playable_streams']} "
                f"after {state.get('elapsed_s')}s)."
            )
            return 2
        if ym_p.exists():
            ym_d["flickr_processing_pending"] = False
            ym_p.write_text(json.dumps(ym_d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        cross_link_flickr_on_youtube(meta, flickr_url)
        print(
            f"✅ VERIFIED PLAYABLE FLICKR URL (ready=1, playable_streams={state['playable_streams']}): {flickr_url}"
        )
        if meta.get("cat_dir"):
            try:
                from agvs_core.export_cleanup import cleanup_verified_project_exports
                cleanup_verified_project_exports(Path(meta["cat_dir"]))
            except Exception:
                pass
        return 0

    if not args.force:
        from agvs_core.export_cleanup import _is_flickr_explicitly_skipped

        ym_p = proj_p / "youtube_metadata.json"
        ym_d = json.loads(ym_p.read_text(encoding="utf-8")) if ym_p.exists() else {}
        if _is_flickr_explicitly_skipped(proj_p, ym_d):
            print(
                f"[Flickr Skip] {proj_p.name}: Flickr is disabled for this project "
                "(Option B Dual-YouTube drops Flickr entirely, or flickr_publishing=skip). Pass --force to override."
            )
            return 0

    effective_privacy = resolve_project_flickr_privacy(
        proj_p,
        explicit_privacy=args.privacy,
        allow_public_on_restricted=args.allow_public_on_restricted,
    )
    is_public, is_friend, is_family, _, _ = flickr_privacy_to_flags(effective_privacy)

    meta = extract_project_metadata(proj_p, edition=args.edition)
    meta["privacy"] = effective_privacy
    video_file = Path(args.video_file).expanduser().resolve() if args.video_file else meta["video_file"]
    if not video_file or not video_file.exists():
        sys.exit(f"Error: Video file not found: {video_file}")

    title = args.title or meta["title"]
    description = meta["description"]
    tags = meta["tags"]
    album = args.album or meta.get("album", "2026 Fall Mallorca Cycling")
    meta["album"] = album

    lat, lon = meta.get("lat"), meta.get("lon")
    if args.geo:
        try:
            parts = [float(x.strip()) for x in args.geo.split(",")]
            lat, lon = parts[0], parts[1]
        except Exception:
            pass

    print(
        f"[Flickr Privacy] Uploading '{proj_p.name}' with privacy='{effective_privacy}' "
        f"(is_public={int(is_public)}, is_friend={int(is_friend)}, is_family={int(is_family)})...",
        flush=True,
    )
    photo_id = upload_video_to_flickr(
        session,
        video_path=video_file,
        title=title,
        description=description,
        tags=tags,
        is_public=is_public,
        is_family=is_family,
        is_friend=is_friend,
        expected_edition=args.edition,
    )
    ready_state: dict[str, Any] = {"is_playable": False, "ready": 0, "pending": 1, "playable_streams": 0}
    if not args.no_wait_ready:
        ready_state = wait_for_flickr_video_ready_and_lock_perms(
            session,
            photo_id,
            privacy=effective_privacy,
            timeout_s=args.wait_timeout_sec,
        )
    if meta.get("date_taken"):
        set_photo_date_taken(session, photo_id, meta["date_taken"])
    if lat and lon:
        set_photo_geolocation(
            session,
            photo_id,
            lat,
            lon,
            is_public=is_public,
            is_friend=is_friend,
            is_family=is_family,
        )
    if album:
        assign_photo_to_album(session, photo_id, album)

    username = token_info.get("username", "apkom")
    flickr_url = f"https://www.flickr.com/photos/{username}/{photo_id}/"
    register_in_flickr_index(meta, flickr_url)

    if not ready_state.get("is_playable"):
        ym_p = proj_p / "youtube_metadata.json"
        if ym_p.exists():
            try:
                ym_d = json.loads(ym_p.read_text(encoding="utf-8"))
                ym_d["published_flickr_url"] = flickr_url
                ym_d["flickr_privacy"] = effective_privacy
                ym_d["flickr_processing_pending"] = True
                ym_p.write_text(json.dumps(ym_d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            except Exception:
                pass
        print(
            f"⏳ [FLICKR STILL PROCESSING — DO NOT SHARE YET] {flickr_url} "
            f"(ready={ready_state.get('ready')}, pending={ready_state.get('pending')}, "
            f"playable_streams={ready_state.get('playable_streams')}). "
            f"Hold WhatsApp/family sharing & YouTube cross-link until Flickr finishes server-side transcoding "
            f"(run `--verify-ready {photo_id}` to confirm playback and clean up exports)."
        )
        return 0

    cross_link_flickr_on_youtube(meta, flickr_url)
    print(f"✅ Live Flickr URL (verified playable, streams={ready_state.get('playable_streams')}): {flickr_url}")
    if meta.get("cat_dir"):
        try:
            from agvs_core.export_cleanup import cleanup_verified_project_exports
            cleanup_verified_project_exports(Path(meta["cat_dir"]))
        except Exception:
            pass
    return 0
