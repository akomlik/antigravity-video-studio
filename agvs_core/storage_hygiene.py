"""
agvs_core/storage_hygiene.py
AGVS v3.3 Zero-Bloat Storage Hygiene, 3-Stage Post-Publish Media Lifecycle & Keeper Still -> Lightroom Classic Import.

Implements four coordinated capabilities:
  1. Strict Google Drive Recipe-vs-Scratch Separation (`evacuate_catalog_transient_files`):
     Preserves ONLY the `< 2 MB` permanent reconstruction recipe inside `04_Project_Catalog/<YEAR>/<project>/`
     (`Storyboard.md`, `timeline_spec.json`, `narration_scripts.json`, `project_manifest.json`, `*.fcproj`,
     `*.srt`, `youtube_metadata.json`, `facebook_promo.md`, `qa_audit_report.md`, `thumbnail*`,
     `lightroom_stills_imported.json`) while evacuating or purging regenerable `.wav`, `full_audio_*.m4a`,
     and `overlays/` bloat to `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/`.
  2. Stage A — Immediate Post-Publish Transient Purge (`stage_a_purge_published_transients`):
     Once verified live on YouTube + Flickr (or YouTube + explicit `flickr_publishing: skip`), purges
     `~/Movies/Exports/`, `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/`, `*_qa_proxy.mp4`,
     catalog transient `.wav`/`.m4a`/`overlays/`, `.proxies/`, `.flashback_candidates/`, and ONLY
     `.HEIC`/RAW-derived duplicate `.jpg` proxies (never touching standalone camera `.JPG` originals).
  3. Stage B (`> 30–60d`) & Stage C (`> 365d`) Media Tiering & Sunset (`stage_b_tier_hot_to_cold_ssd`,
     `stage_c_sunset_cold_raw_video`):
     Migrates aged published `~/Movies/<YEAR>/<project>/` folders to `/Volumes/Crucial-4T/Movies/<YEAR>/`
     with automatic `.fcproj` + `project_manifest.json` relinking, and (after `>= 365d` + verified YouTube 4K
     + verified Lightroom still import + `--confirm-sunset`) sunsets multi-GB raw `.MP4`/`.MOV` camera rolls.
  4. Automated Keeper `.HEIC` / Still Import into Lightroom Classic (`import_project_keeper_stills_to_lightroom`):
     Filters out `calibration_clock_only` Garmin/`bigclock.app` shots, `.HEIC`-derived `.jpg` proxies, and
     near-identical burst duplicates (preserving all Storyboard/timeline-featured stills), imports keeper
     originals into `~/Pictures/<YEAR>/<YYYY-MM-DD>/` via `lightroom` MCP, and stamps interpolated GPX
     coordinates + ride/locality keywords automatically.
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

from agvs_core.config import (
    get_build_scratch_root,
    get_cache_dir,
    get_cold_masters_dir,
    get_cold_media_dir,
    get_exports_dir,
    get_hot_media_dir,
    get_pictures_import_dir,
    get_project_build_scratch_dir,
    get_studio_root,
    load_config,
)
from agvs_core.export_cleanup import (
    cleanup_verified_project_exports,
    match_project_export_files,
    verify_project_publish_completion,
)
from agvs_core.flashback_lrcat import (
    _invoke_lightroom_mcp_tool,
    find_active_lightroom_catalog,
    parse_gpx_track,
    relink_json_file,
    select_primary_ride_gpx,
)

RAW_MASTER_STILL_EXTS = {
    ".heic",
    ".heif",
    ".rw2",
    ".dng",
    ".pef",
    ".cr3",
    ".cr2",
    ".nef",
    ".arw",
    ".orf",
    ".raf",
}
STANDALONE_JPEG_EXTS = {".jpg", ".jpeg"}
SUNSET_RAW_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".lrf", ".thm"}

RECIPE_EXACT_FILENAMES = {
    "storyboard.md",
    "timeline_spec.json",
    "narration_scripts.json",
    "project_manifest.json",
    "youtube_metadata.json",
    "flickr_metadata.json",
    "facebook_promo.md",
    "qa_audit_report.md",
    "lightroom_stills_imported.json",
    "master_archive_receipt.json",
}
RECIPE_SUFFIXES = {".fcproj", ".srt"}
TRANSIENT_CATALOG_DIRS = {"overlays", ".proxies", ".flashback_candidates", "generated"}
TRANSIENT_RAW_DIRS = {".proxies", ".flashback_candidates", "overlays", "generated"}


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for p in path.rglob("*"):
        if p.is_file() or p.is_symlink():
            try:
                total += p.lstat().st_size
            except OSError:
                pass
    return total


def _parse_iso_utc(ts_str: Any) -> Optional[dt.datetime]:
    if not ts_str or not isinstance(ts_str, str):
        return None
    s = ts_str.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def parse_project_date(cat_dir: Path) -> Optional[dt.date]:
    """Extract shoot date `YYYY-MM-DD` from project folder prefix or `project_manifest.json`."""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[^0-9]|$)", cat_dir.name)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    manifest_p = cat_dir / "project_manifest.json"
    if manifest_p.exists():
        try:
            man = json.loads(manifest_p.read_text(encoding="utf-8"))
            for item in man.get("media_inventory") or []:
                ts = _parse_iso_utc((item or {}).get("creation_time_utc"))
                if ts is not None:
                    return ts.date()
        except Exception:
            pass
    return None


def is_catalog_recipe_entry(entry: Path) -> bool:
    """Return True iff `entry` inside `04_Project_Catalog/<YEAR>/<project>/` belongs to the permanent `< 2 MB` recipe."""
    if entry.is_dir():
        return False
    low = entry.name.lower()
    if low in RECIPE_EXACT_FILENAMES:
        return True
    if entry.suffix.lower() in RECIPE_SUFFIXES:
        return True
    if low.startswith("thumbnail") and entry.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
        return True
    return False


def is_catalog_transient_entry(entry: Path) -> bool:
    """Return True iff `entry` inside `04_Project_Catalog/<YEAR>/<project>/` is regenerable build scratch."""
    low = entry.name.lower()
    if entry.is_dir():
        return low in TRANSIENT_CATALOG_DIRS
    if entry.suffix.lower() in {".wav", ".aac", ".pcm"}:
        return True
    if low.startswith("full_audio_") and entry.suffix.lower() in {".m4a", ".mp4", ".wav"}:
        return True
    if low.startswith(("voiceover_", "dialog_cut", "camera_audio_master", "bgm_bed_master", "sfx_master")):
        return True
    if low.startswith(".whisper_") and low.endswith("_cache.json"):
        return True
    if low == "offline_transcripts.json":
        return True
    return False


def classify_catalog_project_files(cat_dir: Path) -> dict[str, Any]:
    """Partition top-level entries of `cat_dir` into permanent `recipe` vs regenerable `transient` artifacts."""
    cat_dir = Path(cat_dir).expanduser().resolve()
    recipe_entries: list[Path] = []
    transient_entries: list[Path] = []
    if cat_dir.exists():
        for entry in sorted(cat_dir.iterdir()):
            if entry.name == ".DS_Store":
                continue
            if is_catalog_transient_entry(entry):
                transient_entries.append(entry)
            else:
                recipe_entries.append(entry)
    recipe_bytes = sum(_dir_size_bytes(p) for p in recipe_entries)
    transient_bytes = sum(_dir_size_bytes(p) for p in transient_entries)
    return {
        "recipe_entries": recipe_entries,
        "transient_entries": transient_entries,
        "recipe_mb": round(recipe_bytes / (1024 * 1024), 2),
        "transient_mb": round(transient_bytes / (1024 * 1024), 2),
    }


def _newest_mtime_epoch(cat_dir: Path) -> float:
    newest = 0.0
    if not cat_dir.exists():
        return newest
    for p in cat_dir.rglob("*"):
        try:
            newest = max(newest, p.lstat().st_mtime)
        except OSError:
            pass
    return newest


def evacuate_catalog_transient_files(
    cat_dir: Path | str,
    *,
    studio_root: Optional[Path] = None,
    scratch_root: Optional[Path] = None,
    active_grace_minutes: float = 45.0,
    include_recent: bool = False,
    dry_run: bool = False,
    now_epoch: Optional[float] = None,
) -> dict[str, Any]:
    """Evacuate or purge regenerable build bloat from `04_Project_Catalog/<YEAR>/<project>/`.

    - Skips projects modified within `active_grace_minutes` unless `include_recent=True` (protecting active builds).
    - Published projects (`ready_to_clean == True`): deletes transient files directly from Google Drive.
    - Unpublished projects: moves transient files to `<scratch_root>/<YEAR>/<project>/` and updates `.fcproj`
      paths so work-in-progress timelines remain 100% playable in FilmCraft without rebuilding.
    """
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    classified = classify_catalog_project_files(cat_p)
    transients: list[Path] = classified["transient_entries"]
    candidate_mb = classified["transient_mb"]

    pub_status = verify_project_publish_completion(cat_p, studio_root=root)
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    newest_ts = _newest_mtime_epoch(cat_p)
    age_min = (now_ts - newest_ts) / 60.0 if newest_ts > 0 else 1e9

    if not transients:
        return {
            "project_name": cat_p.name,
            "status": "clean",
            "mode": "noop",
            "evacuated_mb": 0.0,
            "recipe_mb": classified["recipe_mb"],
            "items": [],
            "dry_run": dry_run,
        }

    if not include_recent and age_min < active_grace_minutes:
        return {
            "project_name": cat_p.name,
            "status": "skipped_active_build",
            "mode": "protected_in_flight",
            "minutes_since_last_write": round(age_min, 1),
            "candidate_mb": candidate_mb,
            "evacuated_mb": 0.0,
            "recipe_mb": classified["recipe_mb"],
            "items": [p.name for p in transients],
            "dry_run": dry_run,
        }

    year_str = cat_p.parent.name if re.match(r"^\d{4}$", cat_p.parent.name) else "misc"
    eff_scratch_root = (scratch_root or get_build_scratch_root()).expanduser().resolve()
    dest_scratch = eff_scratch_root / year_str / cat_p.name
    is_published = bool(pub_status["ready_to_clean"])
    mode = "purge_published" if is_published else "move_to_scratch"

    if not dry_run:
        if is_published:
            for item in transients:
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
        else:
            dest_scratch.mkdir(parents=True, exist_ok=True)
            for item in transients:
                target = dest_scratch / item.name
                if target.exists():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        target.unlink(missing_ok=True)
                shutil.move(str(item), str(target))
            # Rewrite moved transient references inside `.fcproj` so FilmCraft finds them seamlessly
            for fcproj in sorted(cat_p.glob("*.fcproj")):
                txt = fcproj.read_text(encoding="utf-8")
                updated_txt = txt
                for item in transients:
                    old_abs = f"{cat_p}/{item.name}"
                    new_abs = f"{dest_scratch}/{item.name}"
                    updated_txt = updated_txt.replace(old_abs, new_abs)
                if updated_txt != txt:
                    fcproj.write_text(updated_txt, encoding="utf-8")

    return {
        "project_name": cat_p.name,
        "status": "evacuated" if not dry_run else "dry_run_ready",
        "mode": mode,
        "scratch_dir": None if is_published else str(dest_scratch),
        "evacuated_mb": candidate_mb if not dry_run else 0.0,
        "candidate_mb": candidate_mb,
        "recipe_mb": classified["recipe_mb"],
        "items": [p.name for p in transients],
        "dry_run": dry_run,
    }


def find_heic_or_raw_duplicate_jpegs(raw_dir: Path) -> list[Path]:
    """Return top-level `.jpg`/`.jpeg` files in `raw_dir` that have a same-stem `.HEIC`/RAW master sibling.

    Strictly preserves standalone `.JPG` originals (e.g., BleeqUP Rover `IMG_*.JPG` or Lumix JPEGs without RAW).
    """
    raw_p = Path(raw_dir).expanduser().resolve()
    if not raw_p.exists() or not raw_p.is_dir():
        return []
    master_stems = {
        entry.stem.lower()
        for entry in raw_p.iterdir()
        if entry.is_file() and entry.suffix.lower() in RAW_MASTER_STILL_EXTS
    }
    if not master_stems:
        return []
    dups: list[Path] = []
    for entry in sorted(raw_p.iterdir()):
        if entry.is_file() and entry.suffix.lower() in STANDALONE_JPEG_EXTS:
            if entry.stem.lower() in master_stems:
                dups.append(entry)
    return dups


def _resolve_raw_media_dir_for_catalog(
    cat_dir: Path,
    *,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
) -> Optional[Path]:
    year_str = cat_dir.parent.name
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    for cand in (h_root / year_str / cat_dir.name, c_root / year_str / cat_dir.name):
        if cand.exists():
            return cand
    manifest_p = cat_dir / "project_manifest.json"
    if manifest_p.exists():
        try:
            man = json.loads(manifest_p.read_text(encoding="utf-8"))
            rel = str(man.get("raw_media_folder") or "").strip().strip("/")
            if rel:
                for root_cand in (h_root, c_root):
                    if (root_cand / rel).exists():
                        return root_cand / rel
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# Stage A: Immediate Post-Publish Transient Purge
# ---------------------------------------------------------------------------


def archive_published_4k_masters(
    cat_dir: Path | str,
    *,
    exports_dir: Optional[Path] = None,
    cold_masters_root: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy finished 4K master `.mp4` exports (`~1.5 GB`) to `/Volumes/Crucial-4T/Masters/<YEAR>/` when mounted.

    Skips transient `_1080p` Flickr downscales and `.srt` sidecars (which already live in `cat_dir`).
    When `Crucial-4T` is unmounted (e.g., while traveling), returns `status='deferred_cold_drive_unmounted'`
    so the caller can either keep the `~1.5 GB` 4K master staged in `~/Movies/Exports/` until home or skip.
    """
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    pub = verify_project_publish_completion(cat_p, studio_root=root)
    if not pub["ready_to_clean"]:
        return {
            "project_name": cat_p.name,
            "status": "protected_unpublished",
            "archived_files": [],
            "archived_mb": 0.0,
            "dry_run": dry_run,
        }

    year_str = cat_p.parent.name
    eff_exports = (exports_dir or (get_exports_dir() / year_str)).expanduser().resolve()
    eff_masters_root = (cold_masters_root or get_cold_masters_dir()).expanduser().resolve()
    matched = match_project_export_files(eff_exports, cat_p.name)
    master_mp4s = [
        f
        for f in matched
        if f.suffix.lower() in {".mp4", ".mov"}
        and "_1080p" not in f.stem.lower()
        and "_voice_audition" not in f.stem.lower()
    ]
    if not master_mp4s:
        receipt_p = cat_p / "master_archive_receipt.json"
        return {
            "project_name": cat_p.name,
            "status": "already_archived" if receipt_p.exists() else "no_export_masters_found",
            "archived_files": [],
            "archived_mb": 0.0,
            "dry_run": dry_run,
        }

    if not _is_cold_destination_mounted(eff_masters_root):
        return {
            "project_name": cat_p.name,
            "status": "deferred_cold_drive_unmounted",
            "cold_masters_root": str(eff_masters_root),
            "staged_files": [f.name for f in master_mp4s],
            "archived_files": [],
            "archived_mb": 0.0,
            "dry_run": dry_run,
        }

    dest_year_dir = eff_masters_root / year_str
    total_bytes = sum(f.stat().st_size for f in master_mp4s)
    cand_mb = round(total_bytes / (1024 * 1024), 2)
    archived_names = [f.name for f in master_mp4s]

    if not dry_run:
        dest_year_dir.mkdir(parents=True, exist_ok=True)
        for src_f in master_mp4s:
            dst_f = dest_year_dir / src_f.name
            if not dst_f.exists() or dst_f.stat().st_size != src_f.stat().st_size:
                shutil.copy2(src_f, dst_f)
            if not dst_f.exists() or dst_f.stat().st_size != src_f.stat().st_size:
                raise RuntimeError(f"4K Master archive byte-parity check failed on {dst_f}")

        receipt = {
            "project_name": cat_p.name,
            "archived_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "masters_dir": str(dest_year_dir),
            "archived_files": archived_names,
            "archived_mb": cand_mb,
            "youtube_url": pub["youtube_url"],
            "flickr_url": pub["flickr_url"],
        }
        (cat_p / "master_archive_receipt.json").write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return {
        "project_name": cat_p.name,
        "status": "archived" if not dry_run else "dry_run_ready",
        "masters_dir": str(dest_year_dir),
        "archived_files": archived_names,
        "archived_mb": cand_mb if not dry_run else 0.0,
        "candidate_mb": cand_mb,
        "dry_run": dry_run,
    }


def _is_special_milestone_raw_preserved(cat_dir: Path) -> bool:
    """Return True if `Storyboard.md` sets `preserve_raw_archive: true` (e.g. 40y reunion / milestone films)."""
    sb_p = cat_dir / "Storyboard.md"
    if not sb_p.exists():
        return False
    txt = sb_p.read_text(encoding="utf-8", errors="replace")
    return bool(re.search(r"^\s*preserve_raw_archive\s*:\s*true\b", txt, re.IGNORECASE | re.MULTILINE))


def purge_published_raw_video(
    cat_dir: Path | str,
    *,
    grace_days: int = 14,
    today: Optional[dt.date] = None,
    raw_media_dir: Optional[Path] = None,
    lrcat_path: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    confirm_purge: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Magic-Movie-style post-publish raw footage cleanup directly from `~/Movies/<YEAR>/<project>/`.

    Once a routine film is verified live on YouTube + Flickr (or `flickr_publishing: skip`), all keeper
    `.HEIC`/still originals are verified imported into Lightroom Classic, and `age_days >= grace_days`
    (default 14 days; `0` for immediate road-trip cleanup), deletes raw `.MP4`/`.MOV`/`DJI_*_D.WAV` rolls
    without requiring external SSD tiering—unless `Storyboard.md` marks `preserve_raw_archive: true`
    (special milestone events like reunions/anniversaries).
    """
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    pub = verify_project_publish_completion(cat_p, studio_root=root)
    if not pub["ready_to_clean"]:
        return {
            "project_name": cat_p.name,
            "status": "protected_unpublished",
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    if _is_special_milestone_raw_preserved(cat_p):
        return {
            "project_name": cat_p.name,
            "status": "protected_special_milestone",
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    eff_today = today or dt.date.today()
    proj_date = parse_project_date(cat_p)
    if proj_date is None:
        return {
            "project_name": cat_p.name,
            "status": "skipped_unknown_project_date",
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    age_days = (eff_today - proj_date).days
    if age_days < grace_days:
        return {
            "project_name": cat_p.name,
            "status": "retained_within_grace_window",
            "age_days": age_days,
            "grace_days": grace_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    eff_raw = (
        Path(raw_media_dir).expanduser().resolve()
        if raw_media_dir is not None
        else _resolve_raw_media_dir_for_catalog(cat_p)
    )
    if not eff_raw or not eff_raw.exists():
        return {
            "project_name": cat_p.name,
            "status": "no_raw_media_dir",
            "age_days": age_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    stills_ok, missing_stills = _verify_keeper_stills_archived_in_lr(cat_p, eff_raw, lrcat_path=lrcat_path)
    if not stills_ok:
        return {
            "project_name": cat_p.name,
            "status": "blocked_unimported_keeper_stills",
            "age_days": age_days,
            "missing_keeper_stills": missing_stills,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    raw_video_files: list[Path] = []
    for entry in sorted(eff_raw.rglob("*")):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        low_name = entry.name.lower()
        if ext in SUNSET_RAW_VIDEO_EXTS or (low_name.startswith("dji_") and low_name.endswith("_d.wav")):
            raw_video_files.append(entry)

    if not raw_video_files:
        return {
            "project_name": cat_p.name,
            "status": "already_purged",
            "age_days": age_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    cand_mb = round(sum(p.stat().st_size for p in raw_video_files) / (1024 * 1024), 2)
    if not dry_run and not confirm_purge:
        return {
            "project_name": cat_p.name,
            "status": "requires_confirm_purge",
            "age_days": age_days,
            "candidate_mb": cand_mb,
            "freed_mb": 0.0,
            "video_files": [p.name for p in raw_video_files],
            "dry_run": dry_run,
        }

    if not dry_run and confirm_purge:
        for vf in raw_video_files:
            vf.unlink(missing_ok=True)
        # Also clean up `.proxies/`, `.flashback_candidates/`, and `.HEIC`-duplicate `.jpg`s
        stage_a_purge_published_transients(cat_p, raw_media_dir=eff_raw, studio_root=root, dry_run=False)

    return {
        "project_name": cat_p.name,
        "status": "raw_video_purged" if not dry_run else "dry_run_ready",
        "age_days": age_days,
        "youtube_url": pub["youtube_url"],
        "candidate_mb": cand_mb,
        "freed_mb": cand_mb if not dry_run else 0.0,
        "video_files": [p.name for p in raw_video_files],
        "dry_run": dry_run,
    }


def stage_a_purge_published_transients(
    cat_dir: Path | str,
    *,
    raw_media_dir: Optional[Path] = None,
    exports_dir: Optional[Path] = None,
    cold_masters_root: Optional[Path] = None,
    archive_masters_if_mounted: bool = True,
    cache_dir: Optional[Path] = None,
    scratch_root: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Purge all regenerable build, proxy, export, and `.HEIC`-duplicate `.jpg` bloat for a verified-published project."""
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    pub = verify_project_publish_completion(cat_p, studio_root=root)
    if not pub["ready_to_clean"]:
        return {
            **pub,
            "stage": "A",
            "status": "protected_unpublished",
            "freed_mb": 0.0,
            "candidate_mb": 0.0,
            "purged_targets": [],
            "dry_run": dry_run,
        }

    year_str = cat_p.parent.name
    eff_cache = (cache_dir or get_cache_dir()).expanduser().resolve()
    eff_scratch_root = (scratch_root or (eff_cache / "build")).expanduser().resolve()
    eff_exports = (exports_dir or (get_exports_dir() / year_str)).expanduser().resolve()
    eff_raw = (
        Path(raw_media_dir).expanduser().resolve()
        if raw_media_dir is not None
        else _resolve_raw_media_dir_for_catalog(cat_p)
    )

    purged_targets: list[str] = []
    candidate_bytes = 0
    master_archive_res: Optional[dict[str, Any]] = None

    # 0. Opportunistically copy finished ~1.5 GB 4K master `.mp4` to `/Volumes/Crucial-4T/Masters/<YEAR>/` if mounted
    if archive_masters_if_mounted:
        master_archive_res = archive_published_4k_masters(
            cat_p,
            exports_dir=eff_exports,
            cold_masters_root=cold_masters_root,
            studio_root=root,
            dry_run=dry_run,
        )

    # 1. Exports (`~/Movies/Exports/<YEAR>/<project>*`)
    exp_res = cleanup_verified_project_exports(
        cat_p,
        exports_dir=eff_exports,
        studio_root=root,
        dry_run=dry_run,
    )
    candidate_bytes += int(float(exp_res.get("candidate_mb", 0.0)) * 1024 * 1024)
    for ef in exp_res.get("export_files") or []:
        purged_targets.append(f"exports/{ef}")

    # 2. External build scratch & QA review proxies (`~/Movies/Cache_And_Previews/...`)
    proj_scratch = eff_scratch_root / year_str / cat_p.name
    if proj_scratch.exists():
        candidate_bytes += _dir_size_bytes(proj_scratch)
        purged_targets.append(f"scratch/{year_str}/{cat_p.name}/")
        if not dry_run:
            shutil.rmtree(proj_scratch, ignore_errors=True)

    if eff_cache.exists():
        for proxy_f in sorted(eff_cache.glob(f"{cat_p.name}*_qa_proxy.mp4")):
            candidate_bytes += _dir_size_bytes(proxy_f)
            purged_targets.append(f"cache/{proxy_f.name}")
            if not dry_run:
                proxy_f.unlink(missing_ok=True)

    # 3. Any remaining transient files inside `04_Project_Catalog/<YEAR>/<project>/`
    cat_cls = classify_catalog_project_files(cat_p)
    for t_entry in cat_cls["transient_entries"]:
        candidate_bytes += _dir_size_bytes(t_entry)
        purged_targets.append(f"catalog/{t_entry.name}")
        if not dry_run:
            if t_entry.is_dir() and not t_entry.is_symlink():
                shutil.rmtree(t_entry, ignore_errors=True)
            else:
                t_entry.unlink(missing_ok=True)

    # 4. Raw media folder `.proxies/`, `.flashback_candidates/`, and `.HEIC`-derived `.jpg` duplicates
    if eff_raw and eff_raw.exists():
        for trans_sub in (".proxies", ".flashback_candidates"):
            sub_p = eff_raw / trans_sub
            if sub_p.exists():
                candidate_bytes += _dir_size_bytes(sub_p)
                purged_targets.append(f"raw/{trans_sub}/")
                if not dry_run:
                    shutil.rmtree(sub_p, ignore_errors=True)

        for dup_jpg in find_heic_or_raw_duplicate_jpegs(eff_raw):
            candidate_bytes += _dir_size_bytes(dup_jpg)
            purged_targets.append(f"raw/{dup_jpg.name}")
            if not dry_run:
                dup_jpg.unlink(missing_ok=True)

    cand_mb = round(candidate_bytes / (1024 * 1024), 2)
    return {
        **pub,
        "stage": "A",
        "status": "purged" if (not dry_run and purged_targets) else ("clean" if not purged_targets else "dry_run_ready"),
        "candidate_mb": cand_mb,
        "freed_mb": cand_mb if not dry_run else 0.0,
        "purged_targets": purged_targets,
        "master_archive": master_archive_res,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Keeper `.HEIC` / Still Discovery & Lightroom Classic Import
# ---------------------------------------------------------------------------


def _collect_referenced_still_stems(cat_dir: Optional[Path]) -> set[str]:
    """Collect photo filename stems explicitly featured in `Storyboard.md` or `timeline_spec.json`."""
    stems: set[str] = set()
    if not cat_dir or not cat_dir.exists():
        return stems
    sb_p = cat_dir / "Storyboard.md"
    if sb_p.exists():
        txt = sb_p.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\b([A-Za-z0-9_-]+)\.(?:heic|heif|jpg|jpeg|rw2|dng|pef|cr3|nef|arw)\b", txt, re.IGNORECASE):
            stems.add(m.group(1).lower())
    spec_p = cat_dir / "timeline_spec.json"
    if spec_p.exists():
        try:
            spec = json.loads(spec_p.read_text(encoding="utf-8"))
            for c in spec.get("cuts") or []:
                src = str((c or {}).get("source") or "")
                if src:
                    stems.add(Path(src).stem.lower())
        except Exception:
            pass
    return stems


def _interpolate_gpx_for_utc(
    gpx_points: list[Any],
    target_utc: dt.datetime,
) -> Optional[tuple[float, float]]:
    """Linearly interpolate `(lat, lon)` along `parse_gpx_track` points for `target_utc` (within `<= 600s` corridor)."""
    timed: list[tuple[float, float, float]] = []
    for pt in gpx_points:
        if isinstance(pt, dict):
            lat, lon, iso_t = pt.get("lat"), pt.get("lon"), pt.get("time")
        elif isinstance(pt, (tuple, list)) and len(pt) >= 3:
            lat, lon, iso_t = pt[0], pt[1], pt[2]
        else:
            continue
        if lat is None or lon is None:
            continue
        t_dt = _parse_iso_utc(iso_t)
        if t_dt is not None:
            timed.append((t_dt.timestamp(), float(lat), float(lon)))
    if not timed:
        return None
    timed.sort(key=lambda x: x[0])
    epochs = [x[0] for x in timed]
    t_ep = target_utc.timestamp()
    if t_ep < epochs[0] - 600.0 or t_ep > epochs[-1] + 600.0:
        return None
    idx = bisect.bisect_left(epochs, t_ep)
    if idx <= 0:
        return round(timed[0][1], 6), round(timed[0][2], 6)
    if idx >= len(timed):
        return round(timed[-1][1], 6), round(timed[-1][2], 6)
    t0, lat0, lon0 = timed[idx - 1]
    t1, lat1, lon1 = timed[idx]
    if abs(t1 - t0) < 1e-3:
        return round(lat0, 6), round(lon0, 6)
    alpha = max(0.0, min(1.0, (t_ep - t0) / (t1 - t0)))
    return round(lat0 + alpha * (lat1 - lat0), 6), round(lon0 + alpha * (lon1 - lon0), 6)


def is_bleequp_rover_still(entry: Path, manifest_item: Optional[dict[str, Any]] = None) -> bool:
    """Return True iff `entry` is a BleeqUP Rover helmet snapshot (NEVER import into Lightroom Classic!)."""
    low = entry.name.lower()
    if re.match(r"^(?:img_\d{10,16}|bleequp_.*|img_rover_.*)\.(?:jpe?g|png|heic|heif)$", low):
        return True
    if manifest_item:
        cam_blob = " ".join(
            str(manifest_item.get(k) or "")
            for k in ("camera_source", "camera_make", "camera_model", "make", "model")
        ).lower()
        if "bleequp" in cam_blob or "rover" in cam_blob:
            return True
    if entry.suffix.lower() in {".jpg", ".jpeg"} and entry.exists():
        try:
            from PIL import Image

            with Image.open(entry) as im:
                ex = im.getexif()
                ex_blob = f"{ex.get(271, '')} {ex.get(272, '')}".lower()
                if "bleequp" in ex_blob or "rover" in ex_blob:
                    return True
        except Exception:
            pass
    return False


def discover_keeper_stills(
    raw_dir: Path | str,
    cat_dir: Optional[Path | str] = None,
    *,
    burst_window_s: float = 2.5,
    include_standalone_jpegs: bool = False,
) -> dict[str, Any]:
    """Identify original `.HEIC`/RAW camera master stills in `raw_dir`, strictly excluding BleeqUP Rover snapshots, calibration shots, `.HEIC`-derived/flashback `.jpg`s, and bursts."""
    raw_p = Path(raw_dir).expanduser().resolve()
    cat_p = Path(cat_dir).expanduser().resolve() if cat_dir else None
    if not raw_p.exists():
        return {
            "keepers": [],
            "skipped_rover": [],
            "skipped_calibration": [],
            "skipped_heic_dup_jpg": [],
            "skipped_non_master_jpg": [],
            "skipped_bursts": [],
        }

    featured_stems = _collect_referenced_still_stems(cat_p)
    manifest_by_name: dict[str, dict[str, Any]] = {}
    manifest_by_stem: dict[str, dict[str, Any]] = {}
    if cat_p and (cat_p / "project_manifest.json").exists():
        try:
            man = json.loads((cat_p / "project_manifest.json").read_text(encoding="utf-8"))
            for item in man.get("media_inventory") or []:
                if isinstance(item, dict) and item.get("filename"):
                    fn = str(item["filename"])
                    manifest_by_name[fn.lower()] = item
                    manifest_by_stem.setdefault(Path(fn).stem.lower(), item)
        except Exception:
            pass

    gpx_points: list[tuple[float, float, Optional[str]]] = []
    primary_gpx, _ = select_primary_ride_gpx(raw_p, project_name=cat_p.name if cat_p else raw_p.name)
    if primary_gpx and primary_gpx.exists():
        try:
            gpx_points, _ = parse_gpx_track(primary_gpx)
        except Exception:
            gpx_points = []

    dup_jpegs = {p.name.lower() for p in find_heic_or_raw_duplicate_jpegs(raw_p)}
    skipped_heic_dup_jpg = sorted(dup_jpegs)
    skipped_rover: list[str] = []
    skipped_non_master_jpg: list[str] = []
    skipped_calibration: list[str] = []
    raw_candidates: list[dict[str, Any]] = []

    for entry in sorted(raw_p.iterdir()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        ext = entry.suffix.lower()
        if ext not in RAW_MASTER_STILL_EXTS and ext not in STANDALONE_JPEG_EXTS:
            continue
        if entry.name.lower() in dup_jpegs:
            continue

        m_item = manifest_by_name.get(entry.name.lower()) or manifest_by_stem.get(entry.stem.lower()) or {}
        if is_bleequp_rover_still(entry, m_item):
            skipped_rover.append(entry.name)
            continue
        if ext in STANDALONE_JPEG_EXTS:
            if not include_standalone_jpegs or entry.name.lower().startswith("thumbnail"):
                skipped_non_master_jpg.append(entry.name)
                continue
        ed = m_item.get("editorial") or {}
        is_cal = bool(ed.get("calibration_clock_only")) or "bigclock" in str(ed.get("notes") or "").lower()
        if is_cal and entry.stem.lower() not in featured_stems:
            skipped_calibration.append(entry.name)
            continue

        ts_utc = _parse_iso_utc(m_item.get("creation_time_utc"))
        if ts_utc is None:
            ts_utc = dt.datetime.fromtimestamp(entry.stat().st_mtime, tz=dt.timezone.utc)

        lat = ed.get("lat") if ed.get("lat") is not None else m_item.get("lat")
        lon = ed.get("lon") if ed.get("lon") is not None else m_item.get("lon")
        ele_m = ed.get("ele_m") if ed.get("ele_m") is not None else m_item.get("ele_m")
        if (lat is None or lon is None) and gpx_points:
            interp = _interpolate_gpx_for_utc(gpx_points, ts_utc)
            if interp is not None:
                lat, lon = interp

        raw_candidates.append({
            "path": entry,
            "filename": entry.name,
            "stem": entry.stem.lower(),
            "size_bytes": entry.stat().st_size,
            "creation_utc": ts_utc,
            "is_featured": entry.stem.lower() in featured_stems,
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
            "ele_m": float(ele_m) if ele_m is not None else None,
        })

    # Burst deduplication: cluster consecutive shots within `<= burst_window_s`
    raw_candidates.sort(key=lambda c: (c["creation_utc"], c["filename"]))
    clusters: list[list[dict[str, Any]]] = []
    for cand in raw_candidates:
        if (
            clusters
            and (cand["creation_utc"] - clusters[-1][-1]["creation_utc"]).total_seconds() <= burst_window_s
        ):
            clusters[-1].append(cand)
        else:
            clusters.append([cand])

    keepers: list[dict[str, Any]] = []
    skipped_bursts: list[str] = []
    for cluster in clusters:
        if len(cluster) == 1:
            keepers.append(cluster[0])
            continue
        featured_in_cluster = [c for c in cluster if c["is_featured"]]
        if featured_in_cluster:
            kept_set = {id(c) for c in featured_in_cluster}
            keepers.extend(featured_in_cluster)
            for c in cluster:
                if id(c) not in kept_set:
                    skipped_bursts.append(c["filename"])
        else:
            best = max(cluster, key=lambda c: (c["size_bytes"], c["filename"]))
            keepers.append(best)
            for c in cluster:
                if c is not best:
                    skipped_bursts.append(c["filename"])

    return {
        "keepers": keepers,
        "skipped_rover": skipped_rover,
        "skipped_calibration": skipped_calibration,
        "skipped_heic_dup_jpg": skipped_heic_dup_jpg,
        "skipped_non_master_jpg": skipped_non_master_jpg,
        "skipped_bursts": skipped_bursts,
    }


def _query_lrcat_existing_filenames(lrcat_path: Optional[Path]) -> set[str]:
    """Read-only SQLite lookup of lowercased `(baseName + '.' + extension)` and `baseName` stems already cataloged in `.lrcat`."""
    existing: set[str] = set()
    if not lrcat_path or not lrcat_path.exists():
        return existing
    uri = f"file:{lrcat_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        try:
            rows = conn.execute("SELECT baseName, extension FROM AgLibraryFile").fetchall()
            for base, ext in rows:
                if base:
                    b_low = str(base).lower()
                    existing.add(b_low)
                    if ext:
                        existing.add(f"{b_low}.{str(ext).lower().lstrip('.')}")
        finally:
            conn.close()
    except Exception:
        pass
    return existing


DEFAULT_LR_REVIEW_COLLECTION_PARENT = "AGVS"
DEFAULT_LR_REVIEW_COLLECTION_LEAF = "Last Import — To Review"
DEFAULT_LR_REVIEW_COLLECTION_PATH = f"{DEFAULT_LR_REVIEW_COLLECTION_PARENT} / {DEFAULT_LR_REVIEW_COLLECTION_LEAF}"


def _extract_storyboard_event_folder(cat_dir: Path) -> Optional[str]:
    """Read optional `lightroom_event_folder: "..."` knob from `Storyboard.md`."""
    sb_p = cat_dir / "Storyboard.md"
    if not sb_p.exists():
        return None
    txt = sb_p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^\s*lightroom_event_folder\s*:\s*[\"']?([^\"'\n#]+)[\"']?", txt, re.MULTILINE)
    if m:
        val = m.group(1).strip().strip("/")
        if val and val.lower() not in {"auto", "none", "null"}:
            return val
    return None


def resolve_lightroom_event_folder(
    cat_dir: Path,
    proj_date: dt.date,
    *,
    pictures_root: Optional[Path] = None,
    event_folder: Optional[str] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> tuple[Path, list[str]]:
    """Resolve event/trip folder under `~/Pictures/` — NEVER creating anonymous date-only `YYYY-MM-DD` folders!

    Priority order:
      1. Explicit `event_folder` argument or `Storyboard.md -> lightroom_event_folder`
         (either `<YEAR>/<Folder>` or `<Folder>` placed under `<YEAR>/`).
      2. Multi-day trip window match in `studio.conf -> storage.lightroom_trip_folders`
         (groups an entire multi-week block—including side excursions like the Mexico Dental leg during the
         Dec 2026 Palm Springs trip—into ONE unified trip folder such as `2026/2026-12-Palm_Springs`).
      3. Existing month-level named trip folder already on disk under `~/Pictures/<YEAR>/`
         matching `YYYY-MM-<TripName>` or `YYYY-MM <TripName>` (e.g., `2026-12-Palm_Springs`, `2024-04 Mallorca`).
      4. Standalone named event folder `~/Pictures/<YEAR>/<cat_dir.name>` (e.g., `2026-07-18_Hamilton_Ride`).
    """
    eff_pics = (pictures_root or get_pictures_import_dir()).expanduser().resolve()
    year_str = f"{proj_date.year:04d}"

    override = (event_folder or _extract_storyboard_event_folder(cat_dir) or "").strip().strip("/")
    if override:
        parts = Path(override).parts
        if len(parts) >= 2 and re.match(r"^\d{4}$", parts[0]):
            return eff_pics / Path(*parts), []
        return eff_pics / year_str / override, []

    rules = trip_rules
    if rules is None:
        conf = load_config()
        rules = (conf.get("storage") or {}).get("lightroom_trip_folders") or []

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        s_raw = str(rule.get("start_date") or "").strip()
        e_raw = str(rule.get("end_date") or "").strip()
        f_raw = str(rule.get("folder") or "").strip().strip("/")
        if not (s_raw and e_raw and f_raw):
            continue
        try:
            s_dt = dt.date.fromisoformat(s_raw)
            e_dt = dt.date.fromisoformat(e_raw)
        except ValueError:
            continue
        if s_dt <= proj_date <= e_dt:
            parts = Path(f_raw).parts
            dest = (eff_pics / Path(*parts)) if (len(parts) >= 2 and re.match(r"^\d{4}$", parts[0])) else (eff_pics / year_str / f_raw)
            rule_kws = [str(k) for k in (rule.get("keywords") or []) if str(k).strip()]
            return dest, rule_kws

    # Check if `~/Pictures/<YEAR>/` already has a month-level trip folder (`YYYY-MM-<Name>` or `YYYY-MM <Name>`)
    year_dir = eff_pics / year_str
    month_prefix = f"{proj_date.year:04d}-{proj_date.month:02d}"
    if year_dir.exists():
        month_trip_matches = [
            d
            for d in sorted(year_dir.iterdir())
            if d.is_dir()
            and d.name.startswith(month_prefix)
            and not re.match(r"^\d{4}-\d{2}-\d{2}(?:[^0-9]|$)", d.name)
            and len(d.name) > len(month_prefix) + 1
        ]
        if len(month_trip_matches) == 1:
            return month_trip_matches[0], []

    # Standalone single-day event: always include descriptive event name, NEVER bare `YYYY-MM-DD`
    folder_name = cat_dir.name
    if re.match(r"^\d{4}-\d{2}-\d{2}$", folder_name):
        folder_name = f"{folder_name}_Event"
    return eff_pics / year_str / folder_name, []


def _infer_project_lightroom_keywords(
    cat_dir: Path,
    has_gpx: bool,
    extra_trip_keywords: Optional[list[str]] = None,
    keepers: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    kws: list[str] = ["AGVS"]
    if has_gpx:
        kws.append("Cycling")
    for tk in extra_trip_keywords or []:
        if tk not in kws:
            kws.append(tk)
    txt_blob = cat_dir.name
    sb_p = cat_dir / "Storyboard.md"
    if sb_p.exists():
        txt_blob += "\n" + sb_p.read_text(encoding="utf-8", errors="replace")[:4000]
    low = txt_blob.lower()
    if any(k in low for k in ("palm springs", "cv link", "indian canyons", "coachella", "tramway")):
        if "California|Palm Springs" not in kws:
            kws.append("California|Palm Springs")
    elif any(k in low for k in ("mallorca", "pollenca", "pollença", "formentor", "tramuntana", "soller", "alcúdia", "alcudia")):
        if "Spain|Mallorca" not in kws:
            kws.append("Spain|Mallorca")
    elif any(k in low for k in ("san jose", "los gatos", "santa cruz", "pescadero", "hamilton")):
        if "California|Bay Area" not in kws:
            kws.append("California|Bay Area")

    # Tag Mexico side-excursion leg if Storyboard/folder mentions Mexico or keeper GPS falls south of US-MX border
    in_mexico_gps = any(
        k.get("lat") is not None
        and k.get("lon") is not None
        and 22.0 <= float(k["lat"]) <= 32.718
        and -117.5 <= float(k["lon"]) <= -109.0
        for k in (keepers or [])
    )
    if in_mexico_gps or any(k in low for k in ("mexico", "algodones", "mexicali", "tijuana", "baja")):
        if "Mexico" not in kws:
            kws.append("Mexico")
    return kws


class _LightroomMCPBatchSession:
    """Persistent stdio JSON-RPC 2.0 session to `@mskalski/lightroom-mcp` with per-folder `import_photos` dedup."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[str]] = None
        self._req_id = 1
        self._imported_sources: set[tuple[str, str]] = set()
        self._collection_ensured: set[str] = set()

    def __enter__(self) -> "_LightroomMCPBatchSession":
        from agvs_core.config import find_binary

        npx_bin = find_binary("npx", required=True)
        env = dict(os.environ, LIGHTROOM_MCP_TOOLSETS="all")
        self._proc = subprocess.Popen(
            [npx_bin, "-y", "@mskalski/lightroom-mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert self._proc.stdin is not None and self._proc.stdout is not None
        init_req = {
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agvs-hygiene-batch", "version": "3.3.0"},
            },
        }
        self._proc.stdin.write(json.dumps(init_req) + "\n")
        self._proc.stdin.flush()
        init_line = self._proc.stdout.readline()
        if not init_line:
            stderr_out = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"lightroom-mcp exited before initialize: {stderr_out.strip()}")
        self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self._proc.stdin.flush()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None

    def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "import_photos":
            key = (str(arguments.get("source_path") or ""), str(arguments.get("collection_name") or ""))
            if key in self._imported_sources:
                return {"success": True, "deduped_batch_folder": True}
            self._imported_sources.add(key)
        elif tool_name == "create_collection":
            ckey = f"{arguments.get('parent') or ''}/{arguments.get('name') or ''}"
            if ckey in self._collection_ensured:
                return {"success": True, "deduped_collection": True}
            self._collection_ensured.add(ckey)

        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        self._req_id += 1
        req_id = self._req_id
        call_req = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        self._proc.stdin.write(json.dumps(call_req) + "\n")
        self._proc.stdin.flush()
        while True:
            line = self._proc.stdout.readline()
            if not line:
                stderr_out = self._proc.stderr.read() if self._proc.stderr else ""
                raise RuntimeError(f"lightroom-mcp closed stdout waiting for {tool_name}: {stderr_out.strip()}")
            msg = json.loads(line)
            if msg.get("id") != req_id:
                continue
            if "error" in msg:
                raise RuntimeError(f"MCP error calling {tool_name}: {msg['error']}")
            result = msg.get("result", {})
            if result.get("isError"):
                err_txt = " ".join(c.get("text", "") for c in result.get("content", []) if isinstance(c, dict))
                raise RuntimeError(f"Lightroom tool {tool_name} failed: {err_txt}")
            for item in result.get("content", []):
                if isinstance(item, dict) and item.get("type") == "text":
                    txt = item.get("text", "").strip()
                    try:
                        return json.loads(txt)
                    except json.JSONDecodeError:
                        return {"raw_text": txt}
            return result


def import_project_keeper_stills_to_lightroom(
    cat_dir: Path | str,
    *,
    raw_media_dir: Optional[Path] = None,
    pictures_root: Optional[Path] = None,
    event_folder: Optional[str] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    lrcat_path: Optional[Path] = None,
    existing_catalog_names: Optional[set[str]] = None,
    collection_name: Optional[str] = None,
    stage_review_collection: bool = True,
    reset_review_collection: bool = True,
    flag_featured_picks: bool = True,
    open_lightroom_for_review: bool = False,
    burst_window_s: float = 2.5,
    keywords: Optional[list[str]] = None,
    mcp_caller: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import keeper `.HEIC`/RAW/standalone-`.JPG` stills into event/trip folder under `~/Pictures/<YEAR>/` + Lightroom Classic.

    - Applies ZERO automatic Develop/RAW import presets (leaving `.HEIC` tones untouched for manual 16:9 crop & slider review).
    - Imports `dest_dir` in a single folder-level `import_photos` call so Lightroom's native `Previous Import` view
      contains the entire batch together rather than just the final photo.
    - Stages newly imported photos into `AGVS / Last Import — To Review` and pre-flags Storyboard/timeline-featured
      hero frames as `Pick` (`P`) so Alexander can immediately cull rejects (`X`), crop `16:9`, and adjust sliders.
    """
    cat_p = Path(cat_dir).expanduser().resolve()
    eff_raw = (
        Path(raw_media_dir).expanduser().resolve()
        if raw_media_dir is not None
        else _resolve_raw_media_dir_for_catalog(cat_p)
    )
    if not eff_raw or not eff_raw.exists():
        return {
            "project_name": cat_p.name,
            "status": "no_raw_media_dir",
            "imported": [],
            "already_in_catalog": [],
            "geotagged": [],
            "dry_run": dry_run,
        }

    disc = discover_keeper_stills(eff_raw, cat_p, burst_window_s=burst_window_s)
    keepers: list[dict[str, Any]] = disc["keepers"]
    if not keepers:
        receipt = {
            "project_name": cat_p.name,
            "verified_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "dest_dir": None,
            "keeper_count": 0,
            "imported_files": [],
            "already_in_catalog": [],
            "skipped_rover": disc["skipped_rover"],
            "skipped_calibration": disc["skipped_calibration"],
            "skipped_heic_dup_jpg": disc["skipped_heic_dup_jpg"],
            "skipped_non_master_jpg": disc["skipped_non_master_jpg"],
            "skipped_bursts": disc["skipped_bursts"],
        }
        if not dry_run and cat_p.exists():
            (cat_p / "lightroom_stills_imported.json").write_text(
                json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        return {
            "project_name": cat_p.name,
            "status": "no_keeper_stills",
            **receipt,
            "geotagged": [],
            "dry_run": dry_run,
        }

    proj_date = parse_project_date(cat_p) or keepers[0]["creation_utc"].date()
    dest_dir, trip_kws = resolve_lightroom_event_folder(
        cat_p,
        proj_date,
        pictures_root=pictures_root,
        event_folder=event_folder,
        trip_rules=trip_rules,
    )

    eff_lrcat = Path(lrcat_path).expanduser().resolve() if lrcat_path else None
    if eff_lrcat is None and existing_catalog_names is None:
        active_lr = find_active_lightroom_catalog()
        if active_lr:
            eff_lrcat = active_lr[0]
    existing_in_lr = (
        existing_catalog_names
        if existing_catalog_names is not None
        else _query_lrcat_existing_filenames(eff_lrcat)
    )

    to_import: list[dict[str, Any]] = []
    already_cataloged: list[str] = []
    for k in keepers:
        if k["filename"].lower() in existing_in_lr or k["stem"] in existing_in_lr:
            already_cataloged.append(k["filename"])
        else:
            to_import.append(k)
            if existing_catalog_names is not None and not dry_run:
                existing_catalog_names.add(k["filename"].lower())
                existing_catalog_names.add(k["stem"])

    has_gpx = any(eff_raw.glob("*.gpx"))
    eff_keywords = (
        keywords
        if keywords is not None
        else _infer_project_lightroom_keywords(
            cat_p,
            has_gpx=has_gpx,
            extra_trip_keywords=trip_kws,
            keepers=keepers,
        )
    )
    caller = mcp_caller or _invoke_lightroom_mcp_tool

    imported_files: list[str] = []
    geotagged_files: list[str] = []
    flagged_pick_files: list[str] = []
    review_collection_used: Optional[str] = DEFAULT_LR_REVIEW_COLLECTION_PATH if stage_review_collection else None

    if not dry_run and to_import:
        from agvs_core.concurrency import acquire_resource
        ctx_lr = acquire_resource("lightroom_catalog", project=cat_p.name, operation="import-keeper-stills")
    else:
        ctx_lr = contextlib.nullcontext()

    with ctx_lr:
      if not dry_run and to_import:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_paths_imported: list[str] = []
        featured_dest_paths: list[str] = []
        for k in to_import:
            src_p: Path = k["path"]
            dst_p = dest_dir / src_p.name
            if not dst_p.exists():
                shutil.copy2(src_p, dst_p)
            imported_files.append(src_p.name)
            dest_paths_imported.append(str(dst_p))
            if k.get("is_featured"):
                featured_dest_paths.append(str(dst_p))
                flagged_pick_files.append(src_p.name)

        # Single folder-level `import_photos` call so Lightroom's built-in `Previous Import` holds the whole batch!
        imp_args: dict[str, Any] = {"source_path": str(dest_dir)}
        if collection_name:
            imp_args["collection_name"] = collection_name
        caller("import_photos", imp_args)

        # Stage into `AGVS / Last Import — To Review` for manual reject cull (`X`), 16:9 crop (`R`), and Develop tweaks
        if stage_review_collection and dest_paths_imported:
            if reset_review_collection:
                try:
                    caller("delete_collection", {"collection_name": DEFAULT_LR_REVIEW_COLLECTION_PATH})
                except Exception:
                    pass
            caller(
                "create_collection",
                {
                    "name": DEFAULT_LR_REVIEW_COLLECTION_LEAF,
                    "parent": DEFAULT_LR_REVIEW_COLLECTION_PARENT,
                },
            )
            caller(
                "add_to_collection",
                {
                    "collection_name": DEFAULT_LR_REVIEW_COLLECTION_PATH,
                    "photo_ids": dest_paths_imported,
                },
            )

        # Pre-flag Storyboard/timeline-featured stills as `Pick` (`P`), leaving other stills unflagged for manual review
        if flag_featured_picks and featured_dest_paths:
            caller(
                "set_rating_and_flag",
                {
                    "photo_ids": featured_dest_paths,
                    "flag": "pick",
                },
            )

        for k in to_import:
            if k["lat"] is not None and k["lon"] is not None:
                dst_p = dest_dir / k["path"].name
                gps_args: dict[str, Any] = {
                    "photo_ids": [str(dst_p)],
                    "latitude": round(float(k["lat"]), 6),
                    "longitude": round(float(k["lon"]), 6),
                }
                if k["ele_m"] is not None:
                    gps_args["altitude"] = round(float(k["ele_m"]), 1)
                caller("set_gps", gps_args)
                geotagged_files.append(k["path"].name)

        if dest_paths_imported and eff_keywords:
            caller(
                "set_keywords",
                {
                    "photo_ids": dest_paths_imported,
                    "add_keywords": eff_keywords,
                    "create_missing": True,
                },
            )

        if open_lightroom_for_review and dest_paths_imported:
            subprocess.run(["open", "-a", "Adobe Lightroom Classic"], check=False)

    receipt = {
        "project_name": cat_p.name,
        "verified_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "dest_dir": str(dest_dir),
        "review_collection": review_collection_used,
        "presets_applied": None,
        "keeper_count": len(keepers),
        "imported_files": imported_files if not dry_run else [k["filename"] for k in to_import],
        "flagged_pick_files": flagged_pick_files if not dry_run else [k["filename"] for k in to_import if k.get("is_featured")],
        "already_in_catalog": already_cataloged,
        "geotagged_files": geotagged_files if not dry_run else [k["filename"] for k in to_import if k["lat"] is not None],
        "keywords_applied": eff_keywords,
        "skipped_rover": disc["skipped_rover"],
        "skipped_calibration": disc["skipped_calibration"],
        "skipped_heic_dup_jpg": disc["skipped_heic_dup_jpg"],
        "skipped_non_master_jpg": disc["skipped_non_master_jpg"],
        "skipped_bursts": disc["skipped_bursts"],
        "review_prompt": (
            f"Ready for review in Lightroom Classic -> '{review_collection_used or 'Previous Import'}' "
            f"({dest_dir.name}): drop rejects (X), apply 16:9 crops (R), and adjust individual images."
        ),
    }
    if not dry_run and cat_p.exists():
        (cat_p / "lightroom_stills_imported.json").write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    return {
        "status": "imported" if (not dry_run and imported_files) else ("already_imported" if not to_import else "dry_run_ready"),
        **receipt,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Stage B (> 30–60 Days): Hot Internal SSD -> Cold External SSD Tiering
# ---------------------------------------------------------------------------


def _is_cold_destination_mounted(cold_root: Path) -> bool:
    """Verify external volume (e.g. `/Volumes/Crucial-4T`) is actually mounted before writing under `/Volumes/`."""
    parts = cold_root.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        vol_mount = Path("/") / "Volumes" / parts[2]
        return vol_mount.exists() and vol_mount.is_dir() and os.access(vol_mount, os.W_OK)
    return cold_root.exists() or (cold_root.parent.exists() and os.access(cold_root.parent, os.W_OK))


def stage_b_tier_hot_to_cold_ssd(
    cat_dir: Path | str,
    *,
    tier_after_days: int = 45,
    today: Optional[dt.date] = None,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Migrate published `~/Movies/<YEAR>/<project>/` older than `tier_after_days` to `/Volumes/Crucial-4T/Movies/<YEAR>/`."""
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    pub = verify_project_publish_completion(cat_p, studio_root=root)
    if not pub["ready_to_clean"]:
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "protected_unpublished",
            "moved_mb": 0.0,
            "dry_run": dry_run,
        }

    eff_today = today or dt.date.today()
    proj_date = parse_project_date(cat_p)
    if proj_date is None:
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "skipped_unknown_project_date",
            "moved_mb": 0.0,
            "dry_run": dry_run,
        }

    age_days = (eff_today - proj_date).days
    if age_days < tier_after_days:
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "retained_hot_recent",
            "age_days": age_days,
            "tier_after_days": tier_after_days,
            "moved_mb": 0.0,
            "dry_run": dry_run,
        }

    year_str = cat_p.parent.name
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    hot_proj = h_root / year_str / cat_p.name
    cold_proj = c_root / year_str / cat_p.name

    if not hot_proj.exists():
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "already_tiered_to_cold" if cold_proj.exists() else "no_hot_media_dir",
            "age_days": age_days,
            "moved_mb": 0.0,
            "dry_run": dry_run,
        }

    if not _is_cold_destination_mounted(c_root):
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "deferred_cold_drive_unmounted",
            "age_days": age_days,
            "cold_root": str(c_root),
            "moved_mb": 0.0,
            "dry_run": dry_run,
        }

    # Purge Stage A transients first so `.proxies/` & `.HEIC`-duplicate `.jpg` bloat are never copied to cold SSD
    stage_a_purge_published_transients(
        cat_p,
        raw_media_dir=hot_proj,
        studio_root=root,
        dry_run=dry_run,
    )

    hot_files = [p for p in sorted(hot_proj.rglob("*")) if p.is_file() and p.name != ".DS_Store"]
    total_bytes = sum(p.stat().st_size for p in hot_files)
    cand_mb = round(total_bytes / (1024 * 1024), 2)
    relinked_files: list[str] = []

    if not dry_run:
        cold_proj.mkdir(parents=True, exist_ok=True)
        for src_f in hot_files:
            rel_f = src_f.relative_to(hot_proj)
            dst_f = cold_proj / rel_f
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            if not dst_f.exists() or dst_f.stat().st_size != src_f.stat().st_size:
                shutil.copy2(src_f, dst_f)

        # Verify 100% file-count & byte-size parity before touching hot originals!
        for src_f in hot_files:
            rel_f = src_f.relative_to(hot_proj)
            dst_f = cold_proj / rel_f
            if not dst_f.exists() or dst_f.stat().st_size != src_f.stat().st_size:
                raise RuntimeError(f"Cold SSD tiering byte-parity check failed on {dst_f}")

        for fcproj in sorted(cat_p.glob("*.fcproj")):
            if relink_json_file(fcproj, str(h_root), str(c_root)):
                relinked_files.append(fcproj.name)
        manifest_p = cat_p / "project_manifest.json"
        if manifest_p.exists() and relink_json_file(manifest_p, str(h_root), str(c_root)):
            relinked_files.append(manifest_p.name)

        shutil.rmtree(hot_proj)

    return {
        "project_name": cat_p.name,
        "stage": "B",
        "status": "tiered_to_cold_ssd" if not dry_run else "dry_run_ready",
        "age_days": age_days,
        "hot_dir": str(hot_proj),
        "cold_dir": str(cold_proj),
        "candidate_mb": cand_mb,
        "moved_mb": cand_mb if not dry_run else 0.0,
        "relinked_files": relinked_files,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Stage C (> 365 Days): Cold Raw-Video Sunset Purge
# ---------------------------------------------------------------------------


def _verify_keeper_stills_archived_in_lr(
    cat_dir: Path,
    cold_proj_dir: Path,
    lrcat_path: Optional[Path] = None,
) -> tuple[bool, list[str]]:
    """Return `(all_verified, missing_keeper_filenames)` before allowing Stage C sunset deletion."""
    disc = discover_keeper_stills(cold_proj_dir, cat_dir)
    keepers = disc["keepers"]
    if not keepers:
        return True, []

    archived_names: set[str] = set()
    receipt_p = cat_dir / "lightroom_stills_imported.json"
    if receipt_p.exists():
        try:
            rec = json.loads(receipt_p.read_text(encoding="utf-8"))
            for fn in (rec.get("imported_files") or []) + (rec.get("already_in_catalog") or []):
                archived_names.add(str(fn).lower())
        except Exception:
            pass

    eff_lrcat = Path(lrcat_path).expanduser().resolve() if lrcat_path else None
    if eff_lrcat is None:
        active_lr = find_active_lightroom_catalog()
        if active_lr:
            eff_lrcat = active_lr[0]
    archived_names.update(_query_lrcat_existing_filenames(eff_lrcat))

    missing = [k["filename"] for k in keepers if k["filename"].lower() not in archived_names]
    return len(missing) == 0, missing


def stage_c_sunset_cold_raw_video(
    cat_dir: Path | str,
    *,
    sunset_after_days: int = 365,
    today: Optional[dt.date] = None,
    cold_root: Optional[Path] = None,
    lrcat_path: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    confirm_sunset: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Purge `>= 365`-day-old cold raw `.MP4`/`.MOV` camera rolls once YouTube 4K + Lightroom stills are verified."""
    cat_p = Path(cat_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    pub = verify_project_publish_completion(cat_p, studio_root=root)
    if not pub["yt_ok"]:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "blocked_missing_youtube_master",
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    eff_today = today or dt.date.today()
    proj_date = parse_project_date(cat_p)
    if proj_date is None:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "skipped_unknown_project_date",
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    age_days = (eff_today - proj_date).days
    if age_days < sunset_after_days:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "retained_cold_within_window",
            "age_days": age_days,
            "sunset_after_days": sunset_after_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    year_str = cat_p.parent.name
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    cold_proj = c_root / year_str / cat_p.name
    if not cold_proj.exists():
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "no_cold_media_dir",
            "age_days": age_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    stills_ok, missing_stills = _verify_keeper_stills_archived_in_lr(cat_p, cold_proj, lrcat_path=lrcat_path)
    if not stills_ok:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "blocked_unimported_keeper_stills",
            "age_days": age_days,
            "missing_keeper_stills": missing_stills,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    raw_video_files: list[Path] = []
    for entry in sorted(cold_proj.rglob("*")):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        low_name = entry.name.lower()
        if ext in SUNSET_RAW_VIDEO_EXTS or (low_name.startswith("dji_") and low_name.endswith("_d.wav")):
            raw_video_files.append(entry)

    cand_bytes = sum(p.stat().st_size for p in raw_video_files)
    cand_mb = round(cand_bytes / (1024 * 1024), 2)

    if not raw_video_files:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "already_sunset",
            "age_days": age_days,
            "freed_mb": 0.0,
            "dry_run": dry_run,
        }

    if not dry_run and not confirm_sunset:
        return {
            "project_name": cat_p.name,
            "stage": "C",
            "status": "requires_confirm_sunset",
            "age_days": age_days,
            "candidate_mb": cand_mb,
            "freed_mb": 0.0,
            "video_files": [p.name for p in raw_video_files],
            "dry_run": dry_run,
        }

    if not dry_run and confirm_sunset:
        for vf in raw_video_files:
            vf.unlink(missing_ok=True)

    return {
        "project_name": cat_p.name,
        "stage": "C",
        "status": "sunset_purged" if not dry_run else "dry_run_ready",
        "age_days": age_days,
        "youtube_url": pub["youtube_url"],
        "candidate_mb": cand_mb,
        "freed_mb": cand_mb if not dry_run else 0.0,
        "video_files": [p.name for p in raw_video_files],
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Unified Studio Audit & CLI (`agvs-hygiene`)
# ---------------------------------------------------------------------------


def _iter_catalog_projects(studio_root: Path, year: Optional[str] = None, project: Optional[str] = None) -> list[Path]:
    cat_root = studio_root / "04_Project_Catalog"
    if not cat_root.exists():
        return []
    projects: list[Path] = []
    year_dirs = [cat_root / year] if year else sorted(p for p in cat_root.iterdir() if p.is_dir() and re.match(r"^\d{4}$", p.name))
    for yd in year_dirs:
        if not yd.exists():
            continue
        for pd in sorted(yd.iterdir()):
            if not pd.is_dir() or pd.name.startswith("."):
                continue
            if project and pd.name != project and str(pd) != project:
                continue
            projects.append(pd)
    return projects


def audit_studio_storage_hygiene(
    studio_root: Optional[Path] = None,
    *,
    year: Optional[str] = None,
    project: Optional[str] = None,
) -> dict[str, Any]:
    """Scan `04_Project_Catalog/` and report Google Drive recipe-vs-transient MB + Stage A/B/C readiness."""
    root = (studio_root or get_studio_root()).resolve()
    rows: list[dict[str, Any]] = []
    total_recipe_mb = 0.0
    total_gdrive_transient_mb = 0.0
    for cat_dir in _iter_catalog_projects(root, year=year, project=project):
        cls = classify_catalog_project_files(cat_dir)
        pub = verify_project_publish_completion(cat_dir, studio_root=root)
        p_date = parse_project_date(cat_dir)
        age_d = (dt.date.today() - p_date).days if p_date else None
        total_recipe_mb += cls["recipe_mb"]
        total_gdrive_transient_mb += cls["transient_mb"]
        rows.append({
            "project_name": cat_dir.name,
            "year": cat_dir.parent.name,
            "age_days": age_d,
            "published_ready": pub["ready_to_clean"],
            "recipe_mb": cls["recipe_mb"],
            "gdrive_transient_mb": cls["transient_mb"],
            "transient_items": [p.name for p in cls["transient_entries"]],
        })
    return {
        "project_count": len(rows),
        "total_recipe_mb": round(total_recipe_mb, 2),
        "total_gdrive_transient_mb": round(total_gdrive_transient_mb, 2),
        "projects": rows,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="AGVS v3.3 Storage Hygiene, 3-Stage Media Lifecycle & Keeper Still -> Lightroom Import CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_stat = sub.add_parser("status", help="Audit Google Drive recipe-vs-transient footprint and lifecycle readiness")
    p_stat.add_argument("--year", help="Filter by 4-digit year (e.g. 2026)")
    p_stat.add_argument("--project", help="Filter by exact project folder name")

    p_evac = sub.add_parser("evacuate-gdrive", help="Evacuate or purge transient build bloat from 04_Project_Catalog/")
    p_evac.add_argument("--year", help="Filter by 4-digit year")
    p_evac.add_argument("--project", help="Filter by exact project folder name")
    p_evac.add_argument("--grace-minutes", type=float, default=45.0, help="Skip projects written within N minutes (default: 45)")
    p_evac.add_argument("--include-recent", action="store_true", help="Include recently modified projects")
    p_evac.add_argument("--dry-run", action="store_true", help="Report actions without modifying files")

    p_imp = sub.add_parser("import-stills", help="Import keeper .HEIC/RAW/still originals into ~/Pictures/<YEAR>/<Event_or_Trip> + Lightroom Classic")
    p_imp.add_argument("--year", help="Filter by 4-digit year")
    p_imp.add_argument("--project", help="Filter by exact project folder name")
    p_imp.add_argument("--event-folder", help="Explicit event/trip subfolder (e.g. '2026/2026-12-Palm_Springs')")
    p_imp.add_argument("--collection", help="Optional additional Lightroom collection name")
    p_imp.add_argument("--open-lr", action="store_true", help="Bring Adobe Lightroom Classic to the foreground for manual cull & 16:9 crop review")
    p_imp.add_argument("--burst-window-s", type=float, default=2.5, help="Burst deduplication window in seconds (default: 2.5)")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview keeper selection & GPX geotags without importing")

    p_life = sub.add_parser("lifecycle", help="Run Stage A (immediate purge + optional 4K master archive), Stage B (>45d cold SSD tier), and/or Stage C (>365d sunset)")
    p_life.add_argument("--stage", choices=["a", "b", "c", "all"], default="a", help="Lifecycle stage(s) to execute (default: a)")
    p_life.add_argument("--year", help="Filter by 4-digit year")
    p_life.add_argument("--project", help="Filter by exact project folder name")
    p_life.add_argument("--tier-after-days", type=int, default=45, help="Stage B hot->cold SSD threshold in days (default: 45)")
    p_life.add_argument("--sunset-after-days", type=int, default=365, help="Stage C cold video sunset threshold in days (default: 365)")
    p_life.add_argument("--confirm-sunset", action="store_true", help="Explicit confirmation required for Stage C raw video deletion")
    p_life.add_argument("--dry-run", action="store_true", help="Preview freed space without deleting or moving files")

    p_praw = sub.add_parser("purge-raw", help="Magic-Movie-style raw camera footage purge once YT+Flickr+Lightroom stills are verified")
    p_praw.add_argument("--year", help="Filter by 4-digit year")
    p_praw.add_argument("--project", help="Filter by exact project folder name")
    p_praw.add_argument("--grace-days", type=int, default=14, help="Post-ride grace window in days (default: 14; pass 0 for immediate)")
    p_praw.add_argument("--confirm", action="store_true", help="Confirm deletion of raw .MP4/.MOV camera rolls")
    p_praw.add_argument("--dry-run", action="store_true", help="Preview reclaimable GB without deleting files")

    args = parser.parse_args(argv)
    root = get_studio_root()

    if args.command == "status":
        res = audit_studio_storage_hygiene(root, year=args.year, project=args.project)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    projects = _iter_catalog_projects(root, year=args.year, project=args.project)
    results: list[dict[str, Any]] = []

    if args.command == "evacuate-gdrive":
        for cat_p in projects:
            results.append(
                evacuate_catalog_transient_files(
                    cat_p,
                    studio_root=root,
                    active_grace_minutes=args.grace_minutes,
                    include_recent=args.include_recent,
                    dry_run=args.dry_run,
                )
            )
    elif args.command == "import-stills":
        active_lr = find_active_lightroom_catalog()
        eff_lrcat = active_lr[0] if active_lr else None
        shared_existing = _query_lrcat_existing_filenames(eff_lrcat)
        if not args.dry_run and projects:
            # Pre-stage copies into target event/trip folders so each folder-level `import_photos` sees the complete batch
            pre_existing = set(shared_existing)
            for cat_p in projects:
                eff_raw = _resolve_raw_media_dir_for_catalog(cat_p)
                if not eff_raw or not eff_raw.exists():
                    continue
                disc = discover_keeper_stills(eff_raw, cat_p, burst_window_s=args.burst_window_s)
                keepers = disc["keepers"]
                if not keepers:
                    continue
                p_date = parse_project_date(cat_p) or keepers[0]["creation_utc"].date()
                dest_dir, _ = resolve_lightroom_event_folder(cat_p, p_date, event_folder=args.event_folder)
                new_k = [
                    k
                    for k in keepers
                    if k["filename"].lower() not in pre_existing and k["stem"] not in pre_existing
                ]
                if new_k:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    for k in new_k:
                        dst_p = dest_dir / k["path"].name
                        if not dst_p.exists():
                            shutil.copy2(k["path"], dst_p)
                        pre_existing.add(k["filename"].lower())
                        pre_existing.add(k["stem"])

            reset_done = False
            with _LightroomMCPBatchSession() as lr_sess:
                for idx, cat_p in enumerate(projects):
                    res_item = import_project_keeper_stills_to_lightroom(
                        cat_p,
                        event_folder=args.event_folder,
                        existing_catalog_names=shared_existing,
                        collection_name=args.collection,
                        reset_review_collection=(not reset_done),
                        open_lightroom_for_review=False,
                        burst_window_s=args.burst_window_s,
                        mcp_caller=lr_sess.call,
                        dry_run=False,
                    )
                    if res_item.get("imported_files"):
                        reset_done = True
                    results.append(res_item)
            if args.open_lr and any(r.get("imported_files") for r in results):
                subprocess.run(["open", "-a", "Adobe Lightroom Classic"], check=False)
        else:
            for idx, cat_p in enumerate(projects):
                results.append(
                    import_project_keeper_stills_to_lightroom(
                        cat_p,
                        event_folder=args.event_folder,
                        existing_catalog_names=shared_existing,
                        collection_name=args.collection,
                        reset_review_collection=(idx == 0),
                        open_lightroom_for_review=(args.open_lr and idx == len(projects) - 1),
                        burst_window_s=args.burst_window_s,
                        dry_run=args.dry_run,
                    )
                )
    elif args.command == "lifecycle":
        stages = ("a", "b", "c") if args.stage == "all" else (args.stage,)
        for cat_p in projects:
            if "a" in stages:
                results.append(stage_a_purge_published_transients(cat_p, studio_root=root, dry_run=args.dry_run))
            if "b" in stages:
                results.append(
                    stage_b_tier_hot_to_cold_ssd(
                        cat_p,
                        tier_after_days=args.tier_after_days,
                        studio_root=root,
                        dry_run=args.dry_run,
                    )
                )
            if "c" in stages:
                results.append(
                    stage_c_sunset_cold_raw_video(
                        cat_p,
                        sunset_after_days=args.sunset_after_days,
                        studio_root=root,
                        confirm_sunset=args.confirm_sunset,
                        dry_run=args.dry_run,
                    )
                )
    elif args.command == "purge-raw":
        for cat_p in projects:
            results.append(
                purge_published_raw_video(
                    cat_p,
                    grace_days=args.grace_days,
                    studio_root=root,
                    confirm_purge=args.confirm,
                    dry_run=args.dry_run,
                )
            )

    print(json.dumps({"count": len(results), "results": results}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
