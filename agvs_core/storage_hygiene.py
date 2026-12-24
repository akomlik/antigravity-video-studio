"""
agvs_core/storage_hygiene.py
AGVS v3.3 Zero-Bloat Storage Hygiene, 3-Stage Post-Publish Media Lifecycle & Keeper Still -> Lightroom Classic Import.

Implements four coordinated capabilities:
  1. Strict Google Drive Recipe-vs-Scratch Separation (`evacuate_catalog_transient_files`):
     Preserves ONLY the `< 2 MB` permanent reconstruction recipe inside `04_Project_Catalog/<YEAR>/<project>/`
     (`Storyboard.md`, `timeline_spec.json`, `narration_scripts.json`, `project_manifest.json`, `*.fcproj`,
     `*.srt`, `youtube_metadata.json`, `facebook_promo.md`, `qa_audit_report.md`, `thumbnail*`,
     `lightroom_stills_imported.json`) while evacuating regenerable `.wav`, `full_audio_*.m4a`,
     and `overlays/` bloat to `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/` (rewriting `.fcproj` paths
     so recent & active-trip movies remain 100% playable offline in FilmCraft).
  2. Stage A — Immediate Post-Publish Export Purge + Active-Trip Offline Playback Scratch Retention (`stage_a_purge_published_transients`):
     Once verified live on YouTube + Flickr (or YouTube + explicit `flickr_publishing: skip`), immediately purges
     `~/Movies/Exports/`, `*_qa_proxy.mp4`, `.proxies/`, `.flashback_candidates/`, and ONLY `.HEIC`/RAW-derived
     duplicate `.jpg` proxies, while RETAINING `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/` across the
     active/latest major event and a 14-day rolling window so recent `.fcproj` timelines play offline in FilmCraft.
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
    "transcript.md",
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
TRANSIENT_CATALOG_DIRS = {"overlays", ".proxies", ".flashback_candidates", "generated", "guides"}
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
    if entry.is_symlink():
        # 0-byte directory symlinks (e.g., `human_vo -> ~/Movies/.../human_vo` or `guides -> .../guides`) add 0 MB to Google Drive.
        return False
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


DEFAULT_OFFLINE_SCRATCH_RETENTION_DAYS = 14


def _should_retain_build_scratch_for_offline_playback(
    cat_dir: Path,
    *,
    studio_root: Optional[Path] = None,
    today: Optional[dt.date] = None,
    scratch_retention_days: int = DEFAULT_OFFLINE_SCRATCH_RETENTION_DAYS,
    protect_latest_event: bool = True,
    purge_recent_scratch: bool = False,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> tuple[bool, str]:
    """
    Determine whether `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/` must be kept locally
    (outside Google Drive and excluded from CrashPlan) so recent and active-trip `.fcproj` timelines
    remain 100% openable and playable offline in FilmCraft without rebuilding.
    """
    if purge_recent_scratch:
        return False, "explicit_purge_recent_scratch"
    eff_today = today or dt.date.today()
    proj_date = parse_project_date(cat_dir)
    if proj_date is not None:
        age_days = (eff_today - proj_date).days
        if age_days < int(scratch_retention_days):
            return True, f"within_{int(scratch_retention_days)}d_offline_window ({age_days}d)"
        if protect_latest_event:
            root = (studio_root or get_studio_root()).resolve()
            proj_ev = resolve_project_event_id(cat_dir, proj_date, trip_rules=trip_rules)
            latest_ev = find_latest_major_event_id(root, today=eff_today, trip_rules=trip_rules)
            if proj_ev and latest_ev and proj_ev == latest_ev:
                return True, f"active_latest_event ({proj_ev})"
    return False, "expired_offline_window"


def _move_catalog_transients_to_scratch_and_relink_fcproj(
    cat_p: Path,
    transients: list[Path],
    dest_scratch: Path,
) -> None:
    """Move catalog transient files/dirs into `dest_scratch` and rewrite `.fcproj` paths in-place."""
    dest_scratch.mkdir(parents=True, exist_ok=True)
    for item in transients:
        target = dest_scratch / item.name
        if target.exists():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)
        shutil.move(str(item), str(target))
    for fcproj in sorted(cat_p.glob("*.fcproj")):
        txt = fcproj.read_text(encoding="utf-8")
        updated_txt = txt
        for item in transients:
            old_abs = f"{cat_p}/{item.name}"
            new_abs = f"{dest_scratch}/{item.name}"
            updated_txt = updated_txt.replace(old_abs, new_abs)
            old_rel = os.path.relpath(old_abs, str(cat_p))
            new_rel = os.path.relpath(new_abs, str(cat_p))
            if item.is_dir():
                updated_txt = updated_txt.replace(f'"{old_rel}/', f'"{new_rel}/')
            else:
                updated_txt = updated_txt.replace(f'"{old_rel}"', f'"{new_rel}"')
        if updated_txt != txt:
            fcproj.write_text(updated_txt, encoding="utf-8")


def evacuate_catalog_transient_files(
    cat_dir: Path | str,
    *,
    studio_root: Optional[Path] = None,
    scratch_root: Optional[Path] = None,
    active_grace_minutes: float = 45.0,
    include_recent: bool = False,
    scratch_retention_days: int = DEFAULT_OFFLINE_SCRATCH_RETENTION_DAYS,
    protect_latest_event: bool = True,
    purge_recent_scratch: bool = False,
    today: Optional[dt.date] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    dry_run: bool = False,
    now_epoch: Optional[float] = None,
) -> dict[str, Any]:
    """Evacuate or purge regenerable build bloat from `04_Project_Catalog/<YEAR>/<project>/`.

    - Skips projects modified within `active_grace_minutes` unless `include_recent=True` (protecting active builds).
    - Unpublished projects OR published projects within the offline-playback window (`< 14d` or active event):
      moves transient files to `<scratch_root>/<YEAR>/<project>/` and updates `.fcproj` paths so timelines
      remain 100% playable offline in FilmCraft while keeping Google Drive `< 2 MB` recipe-only.
    - Aged prior-event published projects (`>= 14d` and outside active event): deletes transient files directly.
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

    # Migrate any real (non-symlink) `human_vo/` directory out of Google Drive into `<raw_media_dir>/human_vo`
    # with a 0-byte directory symlink so irreplaceable human takes live alongside raw camera footage (never purged as scratch!).
    from agvs_core.config import resolve_project_raw_media_dir

    human_vo_p = cat_p / "human_vo"
    human_vo_migrated_mb = 0.0
    raw_vault_dir = resolve_project_raw_media_dir(cat_p, studio_root=root)
    can_migrate_human_vo = (
        human_vo_p.exists()
        and human_vo_p.is_dir()
        and not human_vo_p.is_symlink()
        and raw_vault_dir is not None
        and (include_recent or age_min >= active_grace_minutes)
    )
    if can_migrate_human_vo and raw_vault_dir is not None:
        human_vo_migrated_mb = round(_dir_size_bytes(human_vo_p) / (1024 * 1024), 2)
        if not dry_run:
            ext_human_vo = raw_vault_dir / "human_vo"
            ext_human_vo.mkdir(parents=True, exist_ok=True)
            for child in list(human_vo_p.iterdir()):
                dest_c = ext_human_vo / child.name
                if dest_c.exists():
                    if child.is_file() and child.stat().st_mtime > dest_c.stat().st_mtime:
                        shutil.copy2(child, dest_c)
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                else:
                    shutil.move(str(child), str(dest_c))
            shutil.rmtree(human_vo_p, ignore_errors=True)
            human_vo_p.symlink_to(ext_human_vo, target_is_directory=True)
            classified = classify_catalog_project_files(cat_p)

    if not transients and human_vo_migrated_mb == 0.0:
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
    retain_scratch, retain_reason = _should_retain_build_scratch_for_offline_playback(
        cat_p,
        studio_root=root,
        today=today,
        scratch_retention_days=scratch_retention_days,
        protect_latest_event=protect_latest_event,
        purge_recent_scratch=purge_recent_scratch,
        trip_rules=trip_rules,
    )
    should_purge_outright = is_published and not retain_scratch
    mode = "purge_published" if should_purge_outright else "move_to_scratch"

    if not transients and human_vo_migrated_mb > 0.0:
        return {
            "project_name": cat_p.name,
            "status": "evacuated" if not dry_run else "dry_run_ready",
            "mode": "relocated_human_vo_to_raw_vault",
            "scratch_dir": None,
            "scratch_retention_reason": None,
            "evacuated_mb": human_vo_migrated_mb if not dry_run else 0.0,
            "candidate_mb": human_vo_migrated_mb,
            "recipe_mb": classified["recipe_mb"],
            "items": ["human_vo"],
            "dry_run": dry_run,
        }

    if not dry_run:
        if should_purge_outright:
            for item in transients:
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
        else:
            _move_catalog_transients_to_scratch_and_relink_fcproj(cat_p, transients, dest_scratch)

    return {
        "project_name": cat_p.name,
        "status": "evacuated" if not dry_run else "dry_run_ready",
        "mode": mode,
        "scratch_dir": None if should_purge_outright else str(dest_scratch),
        "scratch_retention_reason": retain_reason if not should_purge_outright else None,
        "evacuated_mb": round(candidate_mb + human_vo_migrated_mb, 2) if not dry_run else 0.0,
        "candidate_mb": round(candidate_mb + human_vo_migrated_mb, 2),
        "recipe_mb": classified["recipe_mb"],
        "items": [p.name for p in transients] + (["human_vo"] if human_vo_migrated_mb > 0.0 else []),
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
    grace_days: int = 30,
    today: Optional[dt.date] = None,
    raw_media_dir: Optional[Path] = None,
    lrcat_path: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    protect_latest_event: bool = True,
    allow_latest_event: bool = False,
    enforce_space_pressure: bool = False,
    hot_free_gb: Optional[float] = None,
    hot_warn_gb: Optional[float] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    confirm_purge: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Event-aware, space-pressure-gated raw footage cleanup from `~/Movies/<YEAR>/<project>/`.

    Protects:
      1. Unpublished films & `preserve_raw_archive: true` milestones.
      2. The active / most recent major event (`status: "protected_latest_event_for_best_of"`) so all raw
         4K footage remains available locally for post-trip Director's Cuts and Season Best-Of compilations.
      3. Analytics maturity (`grace_days`, default 30d) so YouTube view/retention stats accumulate first.
      4. Disk-space pressure gate (`enforce_space_pressure=True` on CLI): retains raw footage whenever
         disk free space is healthy (`>= hot_free_space_warn_gb`, default 120 GB), recommending offload
         of prior events to `/Volumes/Crucial-4T/Movies/` first.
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

    if protect_latest_event and not allow_latest_event:
        proj_ev = resolve_project_event_id(cat_p, proj_date, trip_rules=trip_rules)
        latest_ev = find_latest_major_event_id(root, today=eff_today, trip_rules=trip_rules)
        if proj_ev and latest_ev and proj_ev == latest_ev:
            return {
                "project_name": cat_p.name,
                "status": "protected_latest_event_for_best_of",
                "event_id": proj_ev,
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
    if enforce_space_pressure:
        pol = _load_retention_policy()
        warn_thresh = float(hot_warn_gb if hot_warn_gb is not None else pol["hot_free_space_warn_gb"])
        measured_free = (
            float(hot_free_gb)
            if hot_free_gb is not None
            else get_volume_free_gb(eff_raw if eff_raw else get_hot_media_dir())
        )
        if measured_free is not None and measured_free >= warn_thresh:
            return {
                "project_name": cat_p.name,
                "status": "retained_ample_disk_space",
                "age_days": age_days,
                "hot_free_gb": measured_free,
                "warn_threshold_gb": warn_thresh,
                "freed_mb": 0.0,
                "dry_run": dry_run,
            }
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
        if not entry.is_file() or "human_vo" in entry.parts:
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
    scratch_retention_days: int = DEFAULT_OFFLINE_SCRATCH_RETENTION_DAYS,
    protect_latest_event: bool = True,
    purge_recent_scratch: bool = False,
    today: Optional[dt.date] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Purge multi-GB exports, QA proxies, `.proxies/`, and `.HEIC`-duplicate `.jpg` bloat on publish, while retaining `Cache_And_Previews/build/` across the active trip & 14-day window for offline FilmCraft playback."""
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
    # Retain `Cache_And_Previews/build/<YEAR>/<project>/` across the active event & 14-day rolling window
    # so recent movies remain 100% playable offline in FilmCraft (already outside GDrive & CrashPlan!).
    retain_scratch, retain_reason = _should_retain_build_scratch_for_offline_playback(
        cat_p,
        studio_root=root,
        today=today,
        scratch_retention_days=scratch_retention_days,
        protect_latest_event=protect_latest_event,
        purge_recent_scratch=purge_recent_scratch,
        trip_rules=trip_rules,
    )
    proj_scratch = eff_scratch_root / year_str / cat_p.name
    if proj_scratch.exists() and not retain_scratch:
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
    # If within the offline-playback window, move them to `proj_scratch` and relink `.fcproj` instead of deleting!
    cat_cls = classify_catalog_project_files(cat_p)
    cat_transients = list(cat_cls["transient_entries"])
    if cat_transients:
        for t_entry in cat_transients:
            candidate_bytes += _dir_size_bytes(t_entry)
            act_prefix = "catalog_evacuated" if retain_scratch else "catalog"
            purged_targets.append(f"{act_prefix}/{t_entry.name}")
        if not dry_run:
            if retain_scratch:
                _move_catalog_transients_to_scratch_and_relink_fcproj(cat_p, cat_transients, proj_scratch)
            else:
                for t_entry in cat_transients:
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

        fcproj_files = sorted(cat_p.glob("*.fcproj")) if retain_scratch else []
        fcproj_texts = {fc: fc.read_text(encoding="utf-8") for fc in fcproj_files}
        fcproj_dirty: set[Path] = set()
        for dup_jpg in find_heic_or_raw_duplicate_jpegs(eff_raw):
            candidate_bytes += _dir_size_bytes(dup_jpg)
            purged_targets.append(f"raw/{dup_jpg.name}")
            if not dry_run:
                if retain_scratch and any(dup_jpg.name in t for t in fcproj_texts.values()):
                    scratch_ov = proj_scratch / "overlays"
                    scratch_ov.mkdir(parents=True, exist_ok=True)
                    dst_jpg = scratch_ov / dup_jpg.name
                    shutil.copy2(dup_jpg, dst_jpg)
                    old_abs = str(dup_jpg)
                    new_abs = str(dst_jpg)
                    old_rel = os.path.relpath(old_abs, str(cat_p))
                    new_rel = os.path.relpath(new_abs, str(cat_p))
                    for fc, cur_txt in list(fcproj_texts.items()):
                        nxt_txt = cur_txt.replace(old_abs, new_abs).replace(f'"{old_rel}"', f'"{new_rel}"')
                        if nxt_txt != cur_txt:
                            fcproj_texts[fc] = nxt_txt
                            fcproj_dirty.add(fc)
                dup_jpg.unlink(missing_ok=True)
        for fc in fcproj_dirty:
            fc.write_text(fcproj_texts[fc], encoding="utf-8")

    cand_mb = round(candidate_bytes / (1024 * 1024), 2)
    return {
        **pub,
        "stage": "A",
        "status": "purged" if (not dry_run and purged_targets) else ("clean" if not purged_targets else "dry_run_ready"),
        "candidate_mb": cand_mb,
        "freed_mb": cand_mb if not dry_run else 0.0,
        "purged_targets": purged_targets,
        "scratch_retained_for_offline_playback": retain_scratch,
        "scratch_retention_reason": retain_reason,
        "master_archive": master_archive_res,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Keeper `.HEIC` / Still Discovery & Lightroom Classic Import
# ---------------------------------------------------------------------------


def _normalize_movie_still_stem(raw_name: str) -> str:
    s = Path(raw_name).stem.lower()
    for pref in ("polished_", "pillarbox_"):
        if s.startswith(pref) and len(s) > len(pref):
            s = s[len(pref) :]
    for sfx in ("_4k_hero", "_restored", "_colorized", "_16x9", "_polished"):
        if s.endswith(sfx) and len(s) > len(sfx):
            s = s[: -len(sfx)]
    return s


def _collect_referenced_still_stems(cat_dir: Optional[Path]) -> set[str]:
    """Collect photo filename stems actually used in `timeline_spec.json` (`cuts` + `overlays`), `.fcproj`, or `youtube_metadata.json` (falling back to `Storyboard.md` only before timeline build)."""
    stems: set[str] = set()
    if not cat_dir or not cat_dir.exists():
        return stems

    has_built_timeline = False
    spec_p = cat_dir / "timeline_spec.json"
    if spec_p.exists():
        try:
            spec = json.loads(spec_p.read_text(encoding="utf-8"))
            cuts = spec.get("cuts") or []
            overlays = spec.get("overlays") or []
            if cuts or overlays:
                has_built_timeline = True
            for c in cuts:
                src = str((c or {}).get("source") or (c or {}).get("file") or "")
                if src:
                    stems.add(_normalize_movie_still_stem(src))
            for ov in overlays:
                for k_ov in ("source_image", "image_path", "photo_path", "still_path"):
                    s_img = str((ov or {}).get(k_ov) or "")
                    if s_img:
                        stems.add(_normalize_movie_still_stem(s_img))
        except Exception:
            pass
    for fc_p in cat_dir.glob("*.fcproj"):
        try:
            fc_txt = fc_p.read_text(encoding="utf-8", errors="replace")
            has_built_timeline = True
            for m_fc in re.finditer(
                r'"path"\s*:\s*"([^"]+\.(?:heic|heif|jpg|jpeg|rw2|dng|pef|cr3|nef|arw|png))"',
                fc_txt,
                re.IGNORECASE,
            ):
                stems.add(_normalize_movie_still_stem(m_fc.group(1)))
        except Exception:
            pass
    if not has_built_timeline:
        sb_p = cat_dir / "Storyboard.md"
        if sb_p.exists():
            txt = sb_p.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"\b([A-Za-z0-9_-]+)\.(?:heic|heif|jpg|jpeg|rw2|dng|pef|cr3|nef|arw)\b", txt, re.IGNORECASE):
                stems.add(_normalize_movie_still_stem(m.group(1)))
    yt_p = cat_dir / "youtube_metadata.json"
    if yt_p.exists():
        try:
            ym = json.loads(yt_p.read_text(encoding="utf-8"))
            for k_th in ("hero_image", "prop_cutout"):
                th_v = str(ym.get(k_th) or "")
                if th_v:
                    stems.add(_normalize_movie_still_stem(th_v))
        except Exception:
            pass
    return stems


def resolve_cataloged_movie_still_photo_ids(
    cat_dir: Path | str,
    lrcat_path: Optional[Path] = None,
) -> list[int]:
    """Read-only SQLite lookup returning `Adobe_images.id_local` IDs for stills truly used in `cat_dir` (current-event stills + unambiguous flashbacks, zero generic `IMG_xxxx` cross-year collisions)."""
    cat_p = Path(cat_dir).expanduser().resolve()
    eff_lrcat = lrcat_path
    if eff_lrcat is None:
        active_lr = find_active_lightroom_catalog()
        if active_lr:
            eff_lrcat = active_lr[0]
    if not eff_lrcat or not eff_lrcat.exists() or not cat_p.exists():
        return []

    ev_id = resolve_project_event_id(cat_p) or f"2026/{cat_p.name}"
    proj_year = ev_id.split("/")[0] if re.match(r"^\d{4}/", ev_id) else "2026"
    locality_tok = "mallorca" if "mallorca" in ev_id.lower() else ("palm" if "palm" in ev_id.lower() else "")

    native_proj_stems: set[str] = set()
    man_p = cat_p / "project_manifest.json"
    if man_p.exists():
        try:
            man = json.loads(man_p.read_text(encoding="utf-8"))
            for item in man.get("media_inventory") or man.get("files") or []:
                fn = str((item or {}).get("filename") or "")
                ct = str((item or {}).get("creation_time_utc") or "")
                if fn and ct.startswith(f"{proj_year}-"):
                    native_proj_stems.add(_normalize_movie_still_stem(fn))
        except Exception:
            pass

    still_exts = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".rw2", ".dng", ".pef", ".cr3", ".nef", ".arw", ".tif", ".tiff"}
    used_entries: list[tuple[str, str, str]] = []
    spec_p = cat_p / "timeline_spec.json"
    if spec_p.exists():
        try:
            spec = json.loads(spec_p.read_text(encoding="utf-8"))
            for c in spec.get("cuts") or []:
                src = str((c or {}).get("source") or (c or {}).get("file") or "")
                if src and ((c or {}).get("is_still") or Path(src).suffix.lower() in still_exts):
                    used_entries.append((_normalize_movie_still_stem(src), src, json.dumps(c)))
            for ov in spec.get("overlays") or []:
                for k_ov in ("source_image", "image_path", "photo_path", "still_path"):
                    src = str((ov or {}).get(k_ov) or "")
                    if src:
                        used_entries.append((_normalize_movie_still_stem(src), src, json.dumps(ov)))
        except Exception:
            pass
    for fc_p in cat_p.glob("*.fcproj"):
        try:
            t = fc_p.read_text(encoding="utf-8", errors="replace")
            for m_fc in re.finditer(
                r'"path"\s*:\s*"([^"]+\.(?:heic|heif|jpg|jpeg|rw2|dng|pef|cr3|nef|arw|png))"',
                t,
                re.IGNORECASE,
            ):
                src = m_fc.group(1)
                used_entries.append((_normalize_movie_still_stem(src), src, src))
        except Exception:
            pass
    yt_p = cat_p / "youtube_metadata.json"
    if yt_p.exists():
        try:
            ym = json.loads(yt_p.read_text(encoding="utf-8"))
            for k_th in ("hero_image", "prop_cutout"):
                if ym.get(k_th):
                    src = str(ym[k_th])
                    used_entries.append((_normalize_movie_still_stem(src), src, src))
        except Exception:
            pass

    if not used_entries:
        return []

    sb_txt = (cat_p / "Storyboard.md").read_text(encoding="utf-8", errors="replace") if (cat_p / "Storyboard.md").exists() else ""
    by_st_ctx: dict[str, list[tuple[str, str]]] = {}
    skip_prefixes = ("video_", "dji_", "card_", "polaroid_", "badge_", "bookend_", "thumb", "corner_map", "climb_", "hud_", "lower_third", "split_")
    for st, src, ctx in used_entries:
        if any(st.startswith(p) for p in skip_prefixes):
            continue
        by_st_ctx.setdefault(st, []).append((src, ctx))

    if not by_st_ctx:
        return []

    try:
        conn = sqlite3.connect(f"file:{eff_lrcat}?mode=ro", uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        try:
            placeholders = ",".join("?" for _ in by_st_ctx)
            rows = conn.execute(
                f"""
                SELECT
                    img.id_local AS id_local,
                    rf.absolutePath || f.pathFromRoot AS folder_path,
                    fi.baseName AS base_name
                FROM Adobe_images img
                JOIN AgLibraryFile fi ON img.rootFile = fi.id_local
                JOIN AgLibraryFolder f ON fi.folder = f.id_local
                JOIN AgLibraryRootFolder rf ON f.rootFolder = rf.id_local
                WHERE LOWER(fi.baseName) IN ({placeholders})
                """,
                tuple(by_st_ctx.keys()),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []

    by_stem: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        b = str(r["base_name"] or "").strip().lower()
        if b:
            by_stem.setdefault(b, []).append(dict(r))

    matched_ids: set[int] = set()
    for st, ctx_list in sorted(by_st_ctx.items()):
        cands = by_stem.get(st, [])
        if not cands:
            continue
        # Strip self-project folder path strings before year scanning so `/2026/<project>/` does not inject a false "2026" hint
        cleaned_ctx_parts = [
            re.sub(rf"/{proj_year}/{re.escape(cat_p.name)}", "", src + " " + ctx, flags=re.IGNORECASE)
            for src, ctx in ctx_list
        ]
        sb_lines = [ln for ln in sb_txt.splitlines() if st in ln.lower()]
        stem_ctx = (" ".join(cleaned_ctx_parts) + " " + " ".join(sb_lines)).lower()

        is_generic_img = bool(re.match(r"^img_e?\d{4}$", st))
        cands_same_event = [c for c in cands if ev_id.lower() in str(c["folder_path"] or "").lower()]
        cited_years = set(re.findall(r"\b(199\d|200\d|201\d|202[0-6])\b", stem_ctx))
        non_proj_years = {y for y in cited_years if y != proj_year}

        if not is_generic_img:
            chosen = (
                cands
                if len(cands) == 1
                else ([c for c in cands if any(y in str(c["folder_path"] or "") for y in cited_years)] or cands_same_event)
            )
            if len(chosen) == 1 or cands_same_event:
                for c in (chosen if len(chosen) == 1 else cands_same_event):
                    matched_ids.add(int(c["id_local"]))
            continue

        if cands_same_event and not (non_proj_years and f"lr:{st}" in stem_ctx):
            for c in cands_same_event:
                matched_ids.add(int(c["id_local"]))
            continue

        if st in native_proj_stems and f"lr:{st}" not in stem_ctx:
            continue

        cand_pool = list(cands)
        if cited_years:
            yr_filtered = [
                c
                for c in cand_pool
                if any(f"/{y}/" in str(c["folder_path"] or "") or f"/{y}-" in str(c["folder_path"] or "") for y in cited_years)
            ]
            if yr_filtered:
                cand_pool = yr_filtered
        if len(cand_pool) > 1:
            # Check explicit folder token mention (e.g. "patterson", "cabo", "mallorca", "palm")
            tok_filtered = [
                c
                for c in cand_pool
                if any(
                    tok in stem_ctx and tok in str(c["folder_path"] or "").lower()
                    for tok in ("patterson", "cabo", "mallorca", "palm", "santa cruz", "monterey")
                )
            ]
            if tok_filtered:
                cand_pool = tok_filtered
        if len(cand_pool) > 1 and locality_tok:
            loc_filtered = [c for c in cand_pool if locality_tok in str(c["folder_path"] or "").lower()]
            if loc_filtered:
                cand_pool = loc_filtered

        if len(cand_pool) == 1:
            c0 = cand_pool[0]
            fp0 = str(c0["folder_path"] or "")
            is_archival_or_same_year = (
                f"/{proj_year}/" in fp0
                or "archival_pulls" in stem_ctx
                or "lr_published" in stem_ctx
                or f"lr:{st}" in stem_ctx
                or "flashback" in stem_ctx
                or any(f"/{y}/" in fp0 for y in non_proj_years)
                or (locality_tok and locality_tok in fp0.lower() and "/2025/" in fp0)
            )
            if is_archival_or_same_year:
                matched_ids.add(int(c0["id_local"]))

    return sorted(matched_ids)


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
    """Return True iff `entry` is a BleeqUP Rover helmet snapshot (`IMG_<epoch_ms>.JPG`, `BleeqUp_*`, or EXIF BleeqUP/Rover)."""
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


def _has_real_camera_exif_or_prefix(entry: Path, manifest_item: Optional[dict[str, Any]] = None) -> bool:
    """Return True if a standalone `.jpg` comes from a physical camera (EXIF Make/Model or DJI/Lumix/Pentax filename) rather than a web graphic."""
    low = entry.name.lower()
    if re.match(r"^(?:dji_\d+|p\d{6,8}|dscf?\d+|im?g?p\d{4,6}|apc_\d+)\.jpe?g$", low):
        return True
    if manifest_item and any(manifest_item.get(k) for k in ("camera_make", "camera_model", "make", "model")):
        return True
    if entry.suffix.lower() in {".jpg", ".jpeg"} and entry.exists():
        try:
            from PIL import Image

            with Image.open(entry) as im:
                ex = im.getexif()
                if str(ex.get(271, "")).strip() or str(ex.get(272, "")).strip():
                    return True
        except Exception:
            pass
    return False


def discover_keeper_stills(
    raw_dir: Path | str,
    cat_dir: Optional[Path | str] = None,
    *,
    burst_window_s: float = 2.5,
    include_rover: bool = True,
    include_standalone_jpegs: bool = False,
) -> dict[str, Any]:
    """Identify all camera stills in `raw_dir` (`.HEIC`/RAW, BleeqUP Rover `.JPG`s, and real-camera `.JPG`s) for Lightroom review, excluding calibration shots, `.HEIC`-derived duplicate `.jpg`s, thumbnails, and tight same-camera bursts."""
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
        is_featured_still = entry.stem.lower() in featured_stems
        ed = m_item.get("editorial") or {}
        is_cal = bool(ed.get("calibration_clock_only")) or "bigclock" in str(ed.get("notes") or "").lower()
        if is_cal and not is_featured_still:
            skipped_calibration.append(entry.name)
            continue
        is_rover = is_bleequp_rover_still(entry, m_item)
        if is_rover:
            if is_cal or (not include_rover and not is_featured_still):
                skipped_rover.append(entry.name)
                continue
        elif ext in STANDALONE_JPEG_EXTS:
            low_name = entry.name.lower()
            is_generated_art = low_name.startswith(("thumbnail", "pillarbox_", "contact_strip")) or low_name.endswith(("_head.jpg", "_thumb.jpg", "_strip.jpg"))
            is_real_cam_jpg = _has_real_camera_exif_or_prefix(entry, m_item)
            if is_generated_art or (not include_standalone_jpegs and not is_featured_still and not is_real_cam_jpg):
                skipped_non_master_jpg.append(entry.name)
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
            "camera_family": "rover" if is_rover else "primary_cam",
            "size_bytes": entry.stat().st_size,
            "creation_utc": ts_utc,
            "is_featured": entry.stem.lower() in featured_stems,
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
            "ele_m": float(ele_m) if ele_m is not None else None,
        })

    # Burst deduplication: cluster consecutive shots from the SAME camera family within `<= burst_window_s`
    raw_candidates.sort(key=lambda c: (c["camera_family"], c["creation_utc"], c["filename"]))
    clusters: list[list[dict[str, Any]]] = []
    for cand in raw_candidates:
        if (
            clusters
            and cand["camera_family"] == clusters[-1][-1]["camera_family"]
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


LIGHTROOM_IMPORTED_STILLS_LEDGER_REL = Path("00_Archive_Indexes") / "lightroom_imported_stills_ledger.json"


def _resolve_ledger_studio_root_for_cat(cat_dir: Path, explicit_studio_root: Optional[Path] = None) -> Optional[Path]:
    """Resolve `studio_root` for `cat_dir` only when `cat_dir` actually lives inside an AGVS studio tree."""
    if explicit_studio_root is not None:
        return Path(explicit_studio_root).expanduser().resolve()
    # Walk upward from `cat_dir` looking for `04_Project_Catalog` so `tmp_path` unit tests stay isolated from real studio ledgers
    cur = cat_dir.expanduser().resolve()
    for anc in (cur, *cur.parents):
        if anc.name == "04_Project_Catalog":
            return anc.parent
    return None


def build_still_tombstone_keys(
    project_name: str,
    dest_dir: Optional[Path],
    filename: str,
    size_bytes: Optional[int] = None,
) -> list[str]:
    """Build collision-safe tombstone keys so culled `.HEIC`s never resurrect while future-year iPhone counter wraparounds still import."""
    fn_low = filename.strip().lower()
    keys = [f"proj:{project_name.strip().lower()}/{fn_low}"]
    if dest_dir is not None:
        keys.append(f"dest:{dest_dir.parent.name.lower()}/{dest_dir.name.lower()}/{fn_low}")
    if size_bytes is not None and int(size_bytes) > 0:
        keys.append(f"sig:{fn_low}:{int(size_bytes)}")
    return keys


def load_lightroom_imported_stills_ledger(studio_root: Optional[Path] = None) -> set[str]:
    """Load permanent tombstone keys of stills previously imported/reviewed in Lightroom Classic."""
    if studio_root is None:
        return set()
    p = Path(studio_root).expanduser().resolve() / LIGHTROOM_IMPORTED_STILLS_LEDGER_REL
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return {str(k) for k in (data.get("tombstone_keys") or []) if str(k)}
    except Exception:
        return set()


def record_lightroom_imported_stills_ledger(
    new_keys: set[str] | list[str],
    *,
    studio_root: Optional[Path] = None,
) -> Optional[Path]:
    """Persistently record imported/offered still keys so user-rejected & deleted stills are never re-imported."""
    if studio_root is None or not new_keys:
        return None
    root_p = Path(studio_root).expanduser().resolve()
    ledger_p = root_p / LIGHTROOM_IMPORTED_STILLS_LEDGER_REL
    from agvs_core.concurrency import acquire_resource

    with acquire_resource("archive_ledger", operation="record-lr-stills-tombstone"):
        ledger_p.parent.mkdir(parents=True, exist_ok=True)
        existing_data: dict[str, Any] = {}
        if ledger_p.exists():
            try:
                existing_data = json.loads(ledger_p.read_text(encoding="utf-8"))
            except Exception:
                existing_data = {}
        merged = set(str(k) for k in (existing_data.get("tombstone_keys") or []) if str(k))
        merged.update(str(k) for k in new_keys if str(k))
        payload = {
            "schema_version": "v3.3",
            "updated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "total_keys": len(merged),
            "tombstone_keys": sorted(merged),
        }
        ledger_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return ledger_p


def _load_project_receipt_reviewed_filenames(cat_dir: Path) -> set[str]:
    """Return lowercased filenames & stems previously recorded in `cat_dir / lightroom_stills_imported.json`."""
    rec_p = cat_dir / "lightroom_stills_imported.json"
    if not rec_p.exists():
        return set()
    seen: set[str] = set()
    try:
        rec = json.loads(rec_p.read_text(encoding="utf-8"))
        for field in ("imported_files", "already_in_catalog", "previously_reviewed_or_culled"):
            for fn in rec.get(field) or []:
                s = str(fn).strip().lower()
                if s:
                    seen.add(s)
                    seen.add(Path(s).stem.lower())
    except Exception:
        pass
    return seen


def _query_lrcat_existing_filenames(
    lrcat_path: Optional[Path],
    *,
    year_filter: Optional[str] = None,
    folder_filter: Optional[str] = None,
) -> set[str]:
    """Read-only SQLite lookup of lowercased `(baseName + '.' + extension)` and `baseName` stems already cataloged in `.lrcat`."""
    existing: set[str] = set()
    if not lrcat_path or not lrcat_path.exists():
        return existing
    uri = f"file:{lrcat_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        try:
            rows: list[Any] = []
            eff_like = f"%{folder_filter}/%" if folder_filter else (f"%{year_filter}/%" if year_filter else None)
            if eff_like:
                try:
                    rows = conn.execute(
                        """
                        SELECT fi.baseName, fi.extension
                        FROM AgLibraryFile fi
                        JOIN AgLibraryFolder f ON fi.folder = f.id_local
                        WHERE f.pathFromRoot LIKE ?
                        """,
                        (eff_like,),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute("SELECT baseName, extension FROM AgLibraryFile").fetchall()
            else:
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


def _load_retention_policy() -> dict[str, Any]:
    conf = load_config()
    pol = ((conf.get("storage") or {}).get("retention_policy") or {}) if isinstance(conf, dict) else {}
    return {
        "keep_latest_event_local": bool(pol.get("keep_latest_event_local", True)),
        "min_analytics_maturity_days": int(pol.get("min_analytics_maturity_days", 30)),
        "unlist_review_maturity_days": int(pol.get("unlist_review_maturity_days", 45)),
        "hot_free_space_warn_gb": float(pol.get("hot_free_space_warn_gb", 120.0)),
        "hot_free_space_critical_gb": float(pol.get("hot_free_space_critical_gb", 80.0)),
        "cold_free_space_warn_gb": float(pol.get("cold_free_space_warn_gb", 350.0)),
    }


def resolve_project_event_id(
    cat_dir: Path,
    proj_date: Optional[dt.date] = None,
    *,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> Optional[str]:
    """Resolve major multi-day trip/season event ID (e.g. `'2026/2026-09-Mallorca'`, `'2026/2026-12-Palm_Springs'`)."""
    sb_p = cat_dir / "Storyboard.md"
    if sb_p.exists():
        txt = sb_p.read_text(encoding="utf-8", errors="replace")[:3000]
        m_ev = re.search(r"^\s*(?:event_group|lightroom_event_folder)\s*:\s*([^\n#]+)", txt, re.IGNORECASE | re.MULTILINE)
        if m_ev:
            val = m_ev.group(1).strip().strip("\"'/")
            if val and val.lower() not in {"auto", "none", "null"}:
                return val

    p_dt = proj_date or parse_project_date(cat_dir)
    if p_dt is None:
        return None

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
            if dt.date.fromisoformat(s_raw) <= p_dt <= dt.date.fromisoformat(e_raw):
                return f_raw
        except ValueError:
            continue
    return None


def find_latest_major_event_id(
    studio_root: Optional[Path] = None,
    *,
    today: Optional[dt.date] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> Optional[str]:
    """Identify the active or most recent major event/season that has started on or before `today`."""
    eff_today = today or dt.date.today()
    rules = trip_rules
    if rules is None:
        conf = load_config()
        rules = (conf.get("storage") or {}).get("lightroom_trip_folders") or []

    started_rules: list[tuple[dt.date, dt.date, str]] = []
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
        if s_dt <= eff_today:
            started_rules.append((s_dt, e_dt, f_raw))

    if not started_rules:
        return None
    started_rules.sort(key=lambda x: (x[0], x[1]))
    return started_rules[-1][2]


def get_volume_free_gb(target: Path) -> Optional[float]:
    """Return available disk space in GiB for `target` (or `None` if `/Volumes/<Drive>` is unmounted)."""
    p = Path(target).expanduser()
    parts = p.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        mount_pt = Path("/") / "Volumes" / parts[2]
        if not (mount_pt.exists() and mount_pt.is_dir() and os.access(mount_pt, os.R_OK)):
            return None
        probe = mount_pt
    else:
        probe = p
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
    try:
        return round(shutil.disk_usage(probe).free / (1024**3), 2)
    except Exception:
        return None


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
    movie_used_color_label: Optional[str] = "green",
    flag_featured_picks: bool = False,
    open_lightroom_for_review: bool = False,
    force_reimport: bool = False,
    studio_root: Optional[Path] = None,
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
        else _query_lrcat_existing_filenames(
            eff_lrcat,
            year_filter=f"{proj_date.year:04d}",
            folder_filter=dest_dir.name,
        )
    )
    eff_studio_root = _resolve_ledger_studio_root_for_cat(cat_p, studio_root)
    tombstone_keys = set() if force_reimport else load_lightroom_imported_stills_ledger(eff_studio_root)
    prior_receipt_seen = set() if force_reimport else _load_project_receipt_reviewed_filenames(cat_p)

    to_import: list[dict[str, Any]] = []
    already_cataloged: list[str] = []
    previously_reviewed_or_culled: list[str] = []
    new_tombstone_keys: set[str] = set()
    for k in keepers:
        fn_low = k["filename"].lower()
        k_tkeys = build_still_tombstone_keys(cat_p.name, dest_dir, k["filename"], k.get("size_bytes"))
        new_tombstone_keys.update(k_tkeys)
        if fn_low in existing_in_lr or k["stem"] in existing_in_lr:
            already_cataloged.append(k["filename"])
        elif (not force_reimport) and (
            fn_low in prior_receipt_seen
            or k["stem"] in prior_receipt_seen
            or any(tk in tombstone_keys for tk in k_tkeys)
        ):
            previously_reviewed_or_culled.append(k["filename"])
        else:
            to_import.append(k)
            if existing_catalog_names is not None and not dry_run:
                existing_catalog_names.add(fn_low)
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
    color_labeled_movie_files: list[str] = [k["filename"] for k in keepers if k.get("is_featured")]
    all_featured_dest_paths: list[str] = [str(dest_dir / k["path"].name) for k in keepers if k.get("is_featured")]
    review_collection_used: Optional[str] = DEFAULT_LR_REVIEW_COLLECTION_PATH if stage_review_collection else None

    need_lr_session = (not dry_run) and bool(to_import or (movie_used_color_label and all_featured_dest_paths))
    if need_lr_session:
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
                    if flag_featured_picks:
                        flagged_pick_files.append(src_p.name)

            # Single folder-level `import_photos` call so Lightroom's built-in `Previous Import` holds the whole batch!
            imp_args: dict[str, Any] = {"source_path": str(dest_dir)}
            if collection_name:
                imp_args["collection_name"] = collection_name
            caller("import_photos", imp_args)

            # Stage into `AGVS / Last Import — To Review` for manual Pick/Unflag/Reject (`P`/`U`/`X`), 16:9 crop (`R`), and Develop tweaks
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

        # Mark all Storyboard/timeline-used stills (both newly imported & already cataloged in `dest_dir`,
        # plus any historical flashbacks already in `.lrcat`) with `AGVS|Movies|<project_name>` keyword,
        # while applying Color Label (`"green"`) to newly-staged current-event stills — leaving `Pick`/`Reject` untouched!
        movie_kw_path = f"AGVS|Movies|{cat_p.name}"
        existing_featured_on_disk = [p for p in all_featured_dest_paths if Path(p).exists()]
        cataloged_movie_ids = resolve_cataloged_movie_still_photo_ids(cat_p, eff_lrcat)
        kw_targets: list[str | int] = list(existing_featured_on_disk)
        for cid in cataloged_movie_ids:
            if cid not in kw_targets:
                kw_targets.append(cid)
        if not dry_run and existing_featured_on_disk:
            if movie_used_color_label and movie_used_color_label.lower() != "none":
                caller(
                    "set_color_label",
                    {
                        "photo_ids": existing_featured_on_disk,
                        "label": movie_used_color_label.lower(),
                    },
                )
        if not dry_run and kw_targets:
            caller(
                "set_keywords",
                {
                    "photo_ids": kw_targets,
                    "add_keywords": [movie_kw_path],
                    "create_missing": True,
                },
            )

    receipt = {
        "project_name": cat_p.name,
        "verified_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "dest_dir": str(dest_dir),
        "review_collection": review_collection_used,
        "presets_applied": None,
        "keeper_count": len(keepers),
        "imported_files": imported_files if not dry_run else [k["filename"] for k in to_import],
        "movie_color_label": movie_used_color_label,
        "color_labeled_movie_files": color_labeled_movie_files,
        "flagged_pick_files": flagged_pick_files,
        "already_in_catalog": already_cataloged,
        "previously_reviewed_or_culled": previously_reviewed_or_culled,
        "geotagged_files": geotagged_files if not dry_run else [k["filename"] for k in to_import if k["lat"] is not None],
        "keywords_applied": eff_keywords,
        "skipped_rover": disc["skipped_rover"],
        "skipped_calibration": disc["skipped_calibration"],
        "skipped_heic_dup_jpg": disc["skipped_heic_dup_jpg"],
        "skipped_non_master_jpg": disc["skipped_non_master_jpg"],
        "skipped_bursts": disc["skipped_bursts"],
        "review_prompt": (
            f"Ready for review in Lightroom Classic -> '{review_collection_used or 'Previous Import'}' "
            f"({dest_dir.name}): press Cmd+Opt+Shift+Delete to delete junk directly from Catalog & Disk without leaving the collection, "
            f"apply 16:9 crops (R), and adjust individual images (culled stills are tombstoned and never re-imported)."
        ),
    }
    if not dry_run and cat_p.exists():
        (cat_p / "lightroom_stills_imported.json").write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        record_lightroom_imported_stills_ledger(new_tombstone_keys, studio_root=eff_studio_root)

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
    protect_latest_event: bool = True,
    allow_latest_event: bool = False,
    create_folder_symlink: bool = True,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Migrate published `~/Movies/<YEAR>/<project>/` to `/Volumes/Crucial-4T/Movies/<YEAR>/` and leave a single folder symlink."""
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

    if protect_latest_event and not allow_latest_event:
        proj_ev = resolve_project_event_id(cat_p, proj_date, trip_rules=trip_rules)
        latest_ev = find_latest_major_event_id(root, today=eff_today, trip_rules=trip_rules)
        if proj_ev and latest_ev and proj_ev == latest_ev:
            return {
                "project_name": cat_p.name,
                "stage": "B",
                "status": "retained_latest_event_local_for_best_of",
                "event_id": proj_ev,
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

    if hot_proj.is_symlink() or not hot_proj.exists():
        if not hot_proj.is_symlink() and not hot_proj.exists() and cold_proj.exists() and create_folder_symlink and not dry_run:
            hot_proj.parent.mkdir(parents=True, exist_ok=True)
            hot_proj.symlink_to(cold_proj, target_is_directory=True)
        return {
            "project_name": cat_p.name,
            "stage": "B",
            "status": "already_tiered_to_cold" if cold_proj.exists() else "no_hot_media_dir",
            "age_days": age_days,
            "folder_symlink": str(hot_proj) if hot_proj.is_symlink() else None,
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

    # Purge Stage A transients (including aged build scratch on cold offload) so `.proxies/` & `.HEIC`-duplicate `.jpg` bloat are never copied to cold SSD
    stage_a_purge_published_transients(
        cat_p,
        raw_media_dir=hot_proj,
        studio_root=root,
        purge_recent_scratch=True,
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

        if not create_folder_symlink:
            for fcproj in sorted(cat_p.glob("*.fcproj")):
                if relink_json_file(fcproj, str(h_root), str(c_root)):
                    relinked_files.append(fcproj.name)
            manifest_p = cat_p / "project_manifest.json"
            if manifest_p.exists() and relink_json_file(manifest_p, str(h_root), str(c_root)):
                relinked_files.append(manifest_p.name)

        shutil.rmtree(hot_proj)
        if create_folder_symlink:
            hot_proj.parent.mkdir(parents=True, exist_ok=True)
            hot_proj.symlink_to(cold_proj, target_is_directory=True)

    return {
        "project_name": cat_p.name,
        "stage": "B",
        "status": "tiered_to_cold_ssd" if not dry_run else "dry_run_ready",
        "age_days": age_days,
        "hot_dir": str(hot_proj),
        "cold_dir": str(cold_proj),
        "folder_symlink_created": bool(create_folder_symlink and not dry_run),
        "candidate_mb": cand_mb,
        "moved_mb": cand_mb if not dry_run else 0.0,
        "relinked_files": relinked_files,
        "dry_run": dry_run,
    }


_CRASHPLAN_RESTORE_CWD_PREFIX = (
    "/Applications/CrashPlan.app/Contents/Library/LaunchServices/CrashPlanService.app/Contents/MacOS/"
)


def _compute_normalized_cold_symlink_target(
    raw_target: str,
    *,
    cold_sym_parent: Path,
    cold_year_dir: Path,
    hot_root: Path,
) -> str:
    """
    Normalize a symlink target inside a cold-restored folder (`/Volumes/.../Movies/<YEAR>/<project>`):
    1. Strips CrashPlan 12.2.0's bogus `/Applications/CrashPlan.app/.../MacOS/` prefix prepended to relative symlinks.
    2. Resolves relative paths against their original 3-deep `~/Movies/<YEAR>/<project>` location so non-sibling
       targets (`../../Archival_Pulls/...`, `../../../Pictures/...`) do not break under 4-deep `/Volumes/<SSD>/Movies/<YEAR>/`.
    3. Keeps intra-year sibling targets (`../<other_project>/...`) as clean portable relative paths when the sibling
       folder exists on `cold_year_dir`.
    """
    orig = (
        raw_target[len(_CRASHPLAN_RESTORE_CWD_PREFIX) :]
        if raw_target.startswith(_CRASHPLAN_RESTORE_CWD_PREFIX)
        else raw_target
    )
    if os.path.isabs(orig):
        return orig

    hot_year_dir = hot_root / cold_year_dir.name
    rel_inside_year = cold_sym_parent.relative_to(cold_year_dir)
    hot_parent = hot_year_dir / rel_inside_year
    lexical_abs = os.path.normpath(os.path.join(str(hot_parent), orig))

    if not Path(lexical_abs).exists() and "/Archival_Pulls/" in lexical_abs:
        alt = hot_root / "Archival_Pulls" / lexical_abs.split("/Archival_Pulls/", 1)[1]
        if alt.exists():
            lexical_abs = str(alt)

    hot_year_prefix = str(hot_year_dir) + os.sep
    if lexical_abs.startswith(hot_year_prefix):
        sub = lexical_abs[len(hot_year_prefix) :]
        sibling_proj = sub.split(os.sep, 1)[0]
        if (cold_year_dir / sibling_proj).is_dir():
            return os.path.relpath(str(cold_year_dir / sub), str(cold_sym_parent))
        return lexical_abs
    return lexical_abs


def _repair_cold_folder_symlinks_and_transients(
    cold_proj: Path,
    *,
    cold_year_dir: Path,
    hot_root: Path,
    dry_run: bool = False,
) -> dict[str, int]:
    """Purge restored `.proxies`/`.flashback_candidates` dirs and repair CrashPlan-mangled symlinks in `cold_proj`."""
    removed_transient_dirs = 0
    for td_name in (".proxies", ".flashback_candidates"):
        td = cold_proj / td_name
        if td.exists() and td.is_dir() and not td.is_symlink():
            removed_transient_dirs += 1
            if not dry_run:
                shutil.rmtree(td)

    repaired_symlinks = 0
    for sym in sorted(cold_proj.rglob("*")):
        if not sym.is_symlink():
            continue
        if ".proxies" in sym.parts or ".flashback_candidates" in sym.parts:
            continue
        raw_target = os.readlink(sym)
        fixed_target = _compute_normalized_cold_symlink_target(
            raw_target,
            cold_sym_parent=sym.parent,
            cold_year_dir=cold_year_dir,
            hot_root=hot_root,
        )
        if fixed_target != raw_target:
            repaired_symlinks += 1
            if not dry_run:
                sym.unlink()
                sym.symlink_to(fixed_target)
    return {"repaired_symlinks": repaired_symlinks, "removed_transient_dirs": removed_transient_dirs}


def _find_missing_raw_files_for_cold_link(
    cold_proj: Path,
    hot_proj: Path,
    *,
    cat_dir: Optional[Path],
) -> tuple[bool, list[str]]:
    """
    Return `(has_active_cprestoretmp, missing_filenames)` checking whether `cold_proj ∪ hot_proj`
    satisfies all required raw media from `project_manifest.json` and `timeline_spec.json`.
    """
    has_tmp = any(p.name.startswith(".cprestoretmp") for p in cold_proj.iterdir())
    if cat_dir is None or not cat_dir.is_dir():
        return has_tmp, []

    required: set[str] = set()
    manifest_p = cat_dir / "project_manifest.json"
    if manifest_p.exists():
        try:
            m_data = json.loads(manifest_p.read_text(encoding="utf-8"))
            for item in m_data.get("media_inventory", []):
                fn = item.get("filename") if isinstance(item, dict) else None
                if fn and not str(fn).startswith("."):
                    required.add(Path(str(fn)).name)
        except Exception:
            pass

    spec_p = cat_dir / "timeline_spec.json"
    if not required and spec_p.exists():
        try:
            s_data = json.loads(spec_p.read_text(encoding="utf-8"))
            for cut in s_data.get("cuts", []):
                if not isinstance(cut, dict):
                    continue
                raw_src = str(cut.get("source") or cut.get("clip") or cut.get("filename") or "")
                if not raw_src or "overlays/" in raw_src.replace("\\", "/"):
                    continue
                bn = Path(raw_src).name
                if (
                    bn.startswith(("polished_", "bookend_", "card_", "overlay_", "ai_", "frame_"))
                    or "_4k_hero" in bn.lower()
                    or bn.lower().endswith(("_4k.mp4", "_4k.jpg"))
                ):
                    continue
                required.add(bn)
        except Exception:
            pass

    if not required:
        return has_tmp, []

    present: set[str] = set()
    for d in (cold_proj, hot_proj):
        if d.is_dir() and not d.is_symlink():
            for entry in d.iterdir():
                if not entry.name.startswith("."):
                    present.add(entry.name)

    present_low = {x.lower() for x in present}
    missing: list[str] = []
    for fn in sorted(required):
        if fn in present or fn.lower() in present_low:
            continue
        stem = Path(fn).stem.lower()
        if fn.lower().endswith((".jpg", ".jpeg")) and f"{stem}.heic" in present_low:
            continue
        # Archival flashbacks (`P114*`, `APC_*`, `IMGP*`) or generated stills living in catalog/Archival_Pulls aren't missing raw clips
        if (cat_dir / fn).exists():
            continue
        missing.append(fn)
    return has_tmp, missing


def link_cold_folders_to_hot(
    *,
    year: Optional[str] = None,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    include_incomplete: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Create a single folder-level symlink `~/Movies/<YEAR>/<project> -> /Volumes/Crucial-4T/Movies/<YEAR>/<project>`
    for every completed project folder on the external SSD (e.g. after restoring deleted folders from CrashPlan onto Crucial-4T).
    Repairs CrashPlan-mangled relative symlinks, merges leftover local non-transient files into `cold_proj` before
    replacing stub dirs with the folder symlink, and skips folders with active/incomplete CrashPlan restores unless
    `include_incomplete=True`.
    """
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    s_root = (studio_root or get_studio_root()).expanduser().resolve()
    if not _is_cold_destination_mounted(c_root) or not c_root.exists():
        return {"status": "cold_drive_unmounted", "cold_root": str(c_root), "linked": []}

    year_dirs = (
        [c_root / year]
        if year
        else sorted(p for p in c_root.iterdir() if p.is_dir() and re.match(r"^\d{4}$", p.name))
    )
    actions: list[dict[str, Any]] = []
    for yd in year_dirs:
        if not yd.exists():
            continue
        for cold_proj in sorted(yd.iterdir()):
            if not cold_proj.is_dir() or cold_proj.name.startswith("."):
                continue
            hot_proj = h_root / yd.name / cold_proj.name
            cat_dir = s_root / "04_Project_Catalog" / yd.name / cold_proj.name

            if hot_proj.is_symlink():
                repair_stats = _repair_cold_folder_symlinks_and_transients(
                    cold_proj,
                    cold_year_dir=yd,
                    hot_root=h_root,
                    dry_run=dry_run,
                )
                actions.append(
                    {
                        "project_name": cold_proj.name,
                        "status": "already_symlinked",
                        "symlink": str(hot_proj),
                        **repair_stats,
                    }
                )
                continue

            if not include_incomplete:
                has_tmp, missing_raw = _find_missing_raw_files_for_cold_link(cold_proj, hot_proj, cat_dir=cat_dir)
                if has_tmp or missing_raw:
                    repair_stats = (
                        {"repaired_symlinks": 0, "removed_transient_dirs": 0}
                        if has_tmp
                        else _repair_cold_folder_symlinks_and_transients(
                            cold_proj,
                            cold_year_dir=yd,
                            hot_root=h_root,
                            dry_run=dry_run,
                        )
                    )
                    actions.append(
                        {
                            "project_name": cold_proj.name,
                            "status": "skipped_incomplete_restore",
                            "active_cprestoretmp": has_tmp,
                            "missing_raw_count": len(missing_raw),
                            "missing_sample": missing_raw[:5],
                            **repair_stats,
                        }
                    )
                    continue

            repair_stats = _repair_cold_folder_symlinks_and_transients(
                cold_proj,
                cold_year_dir=yd,
                hot_root=h_root,
                dry_run=dry_run,
            )

            if hot_proj.exists() and hot_proj.is_dir():
                # Merge any remaining local files or symlinks (e.g. .gpx / .HEIC / archival symlinks) into cold_proj,
                # overwriting any smaller/partial target file or broken symlink so zero bytes can ever be lost.
                local_entries = [
                    f
                    for f in sorted(hot_proj.rglob("*"))
                    if (f.is_file() or f.is_symlink())
                    and f.name != ".DS_Store"
                    and ".proxies" not in f.parts
                    and ".flashback_candidates" not in f.parts
                ]
                if not dry_run:
                    for lf in local_entries:
                        rel_f = lf.relative_to(hot_proj)
                        dst_f = cold_proj / rel_f
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        if lf.is_symlink():
                            fixed_sym = _compute_normalized_cold_symlink_target(
                                os.readlink(lf),
                                cold_sym_parent=dst_f.parent,
                                cold_year_dir=yd,
                                hot_root=h_root,
                            )
                            if not dst_f.exists():
                                if dst_f.is_symlink():
                                    dst_f.unlink()
                                dst_f.symlink_to(fixed_sym)
                        else:
                            if dst_f.is_symlink():
                                dst_f.unlink()
                            if not dst_f.exists() or dst_f.stat().st_size < lf.stat().st_size:
                                shutil.copy2(lf, dst_f)
                    shutil.rmtree(hot_proj)
                    hot_proj.symlink_to(cold_proj, target_is_directory=True)
                actions.append(
                    {
                        "project_name": cold_proj.name,
                        "status": "merged_stub_and_symlinked" if not dry_run else "dry_run_merge_and_symlink",
                        "merged_local_files": len(local_entries),
                        "symlink": str(hot_proj),
                        "target": str(cold_proj),
                        **repair_stats,
                    }
                )
            else:
                if not dry_run:
                    hot_proj.parent.mkdir(parents=True, exist_ok=True)
                    hot_proj.symlink_to(cold_proj, target_is_directory=True)
                actions.append(
                    {
                        "project_name": cold_proj.name,
                        "status": "symlinked" if not dry_run else "dry_run_symlink",
                        "symlink": str(hot_proj),
                        "target": str(cold_proj),
                        **repair_stats,
                    }
                )
    return {"status": "ok", "count": len(actions), "linked": actions, "dry_run": dry_run}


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
            for fn in (
                (rec.get("imported_files") or [])
                + (rec.get("already_in_catalog") or [])
                + (rec.get("previously_reviewed_or_culled") or [])
            ):
                archived_names.add(str(fn).lower())
        except Exception:
            pass

    eff_studio_root = _resolve_ledger_studio_root_for_cat(cat_dir)
    tombstones = load_lightroom_imported_stills_ledger(eff_studio_root)
    for k in keepers:
        if any(tk in tombstones for tk in build_still_tombstone_keys(cat_dir.name, None, k["filename"], k.get("size_bytes"))):
            archived_names.add(k["filename"].lower())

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
    protect_latest_event: bool = True,
    allow_latest_event: bool = False,
    enforce_space_pressure: bool = False,
    cold_free_gb: Optional[float] = None,
    cold_warn_gb: Optional[float] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    confirm_sunset: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Purge `>= 365`-day-old cold raw `.MP4`/`.MOV` camera rolls ONLY when space is needed and YouTube 4K + Lightroom stills are verified."""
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

    if protect_latest_event and not allow_latest_event:
        proj_ev = resolve_project_event_id(cat_p, proj_date, trip_rules=trip_rules)
        latest_ev = find_latest_major_event_id(root, today=eff_today, trip_rules=trip_rules)
        if proj_ev and latest_ev and proj_ev == latest_ev:
            return {
                "project_name": cat_p.name,
                "stage": "C",
                "status": "protected_latest_event_for_best_of",
                "event_id": proj_ev,
                "freed_mb": 0.0,
                "dry_run": dry_run,
            }

    c_root_probe = (cold_root or get_cold_media_dir()).expanduser().resolve()
    if enforce_space_pressure:
        pol = _load_retention_policy()
        warn_c = float(cold_warn_gb if cold_warn_gb is not None else pol["cold_free_space_warn_gb"])
        measured_cold_free = float(cold_free_gb) if cold_free_gb is not None else get_volume_free_gb(c_root_probe)
        if measured_cold_free is not None and measured_cold_free >= warn_c:
            return {
                "project_name": cat_p.name,
                "stage": "C",
                "status": "retained_ample_cold_disk_space",
                "cold_free_gb": measured_cold_free,
                "warn_threshold_gb": warn_c,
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
        if not entry.is_file() or "human_vo" in entry.parts:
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


def evaluate_storage_pressure(
    studio_root: Optional[Path] = None,
    *,
    today: Optional[dt.date] = None,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
    hot_free_gb_override: Optional[float] = None,
    cold_free_gb_override: Optional[float] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Evaluate free space on Mac SSD + external Crucial-4T and produce event-grouped retention recommendations."""
    root = (studio_root or get_studio_root()).resolve()
    eff_today = today or dt.date.today()
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    pol = _load_retention_policy()

    hot_free = float(hot_free_gb_override) if hot_free_gb_override is not None else (get_volume_free_gb(h_root) or 0.0)
    cold_mounted = _is_cold_destination_mounted(c_root) or (cold_free_gb_override is not None)
    cold_free = (
        float(cold_free_gb_override)
        if cold_free_gb_override is not None
        else (get_volume_free_gb(c_root) if cold_mounted else None)
    )
    latest_ev = find_latest_major_event_id(root, today=eff_today, trip_rules=trip_rules)

    latest_event_hot_gb = 0.0
    latest_event_projects: list[str] = []
    prior_hot_by_event: dict[str, dict[str, Any]] = {}

    for cat_dir in _iter_catalog_projects(root):
        p_dt = parse_project_date(cat_dir)
        ev_id = resolve_project_event_id(cat_dir, p_dt, trip_rules=trip_rules) or f"{cat_dir.parent.name}/standalone"
        hot_p = h_root / cat_dir.parent.name / cat_dir.name
        if hot_p.exists() and not hot_p.is_symlink():
            sz_gb = round(_dir_size_bytes(hot_p) / (1024**3), 2)
            if sz_gb <= 0.01:
                continue
            if latest_ev and ev_id == latest_ev:
                latest_event_hot_gb = round(latest_event_hot_gb + sz_gb, 2)
                latest_event_projects.append(cat_dir.name)
            else:
                pub = verify_project_publish_completion(cat_dir, studio_root=root)
                bucket = prior_hot_by_event.setdefault(
                    ev_id, {"event_id": ev_id, "hot_gb": 0.0, "published_projects": [], "unpublished_projects": []}
                )
                bucket["hot_gb"] = round(bucket["hot_gb"] + sz_gb, 2)
                if pub["ready_to_clean"]:
                    bucket["published_projects"].append(cat_dir.name)
                else:
                    bucket["unpublished_projects"].append(cat_dir.name)

    offloadable = [b for b in prior_hot_by_event.values() if b["published_projects"]]
    hot_under_pressure = hot_free < pol["hot_free_space_warn_gb"]
    cold_under_pressure = bool(cold_mounted and cold_free is not None and cold_free < pol["cold_free_space_warn_gb"])

    if not hot_under_pressure and not cold_under_pressure:
        rec = "none_healthy"
        cold_note = f" and {cold_free:.1f} GB free on cold SSD" if cold_free is not None else ""
        msg = (
            f"HEALTHY — {hot_free:.1f} GB free on Mac SSD (>= {pol['hot_free_space_warn_gb']:.0f} GB){cold_note}; "
            f"retaining latest event '{latest_ev or 'none'}' ({latest_event_hot_gb:.1f} GB local) and prior events for Best-Of compilations."
        )
    elif hot_under_pressure and offloadable:
        rec = "offload_prior_events_to_cold_ssd"
        off_gb = round(sum(b["hot_gb"] for b in offloadable), 2)
        ev_names = ", ".join(b["event_id"] for b in offloadable)
        msg = (
            f"MAC SSD LOW ({hot_free:.1f} GB < {pol['hot_free_space_warn_gb']:.0f} GB) — "
            f"Offload prior published events ({ev_names}: ~{off_gb:.1f} GB) to {c_root} via `agvs-hygiene offload-event` "
            f"while keeping latest event '{latest_ev}' local."
        )
    elif hot_under_pressure:
        rec = "offload_latest_event_to_cold_ssd"
        msg = (
            f"MAC SSD LOW ({hot_free:.1f} GB < {pol['hot_free_space_warn_gb']:.0f} GB) — "
            f"No prior events remain on internal SSD; consider offloading published rides from '{latest_ev}' to {c_root} "
            f"via `agvs-hygiene offload-event --include-latest-event`."
        )
    else:
        rec = "suggest_oldest_cold_event_cleanup"
        msg = (
            f"COLD SSD LOW ({cold_free:.1f} GB < {pol['cold_free_space_warn_gb']:.0f} GB) — "
            f"Review oldest already-compiled events on {c_root} via `agvs-hygiene best-of` before running `lifecycle --stage c`."
        )

    return {
        "hot_free_gb": hot_free,
        "hot_warn_gb": pol["hot_free_space_warn_gb"],
        "hot_under_pressure": hot_under_pressure,
        "cold_mounted": cold_mounted,
        "cold_free_gb": cold_free,
        "cold_warn_gb": pol["cold_free_space_warn_gb"],
        "cold_under_pressure": cold_under_pressure,
        "latest_event_id": latest_ev,
        "latest_event_hot_gb": latest_event_hot_gb,
        "latest_event_projects": latest_event_projects,
        "offloadable_prior_events": offloadable,
        "recommended_action": rec,
        "advisory_message": msg,
    }


def _extract_project_youtube_ids(cat_dir: Path) -> list[str]:
    yt_meta_p = cat_dir / "youtube_metadata.json"
    if not yt_meta_p.exists():
        return []
    try:
        meta = json.loads(yt_meta_p.read_text(encoding="utf-8"))
    except Exception:
        return []
    ids: list[str] = []
    for key in ("published_video_id", "published_video_id_en", "published_video_id_ru"):
        val = str(meta.get(key) or "").strip()
        if val and val not in ids:
            ids.append(val)
    for url_key in ("published_youtube_url", "published_youtube_url_en", "published_youtube_url_ru"):
        raw_u = str(meta.get(url_key) or "").strip()
        m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", raw_u)
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    ed_urls = meta.get("published_edition_urls")
    if isinstance(ed_urls, dict):
        for raw_u in ed_urls.values():
            m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", str(raw_u or ""))
            if m and m.group(1) not in ids:
                ids.append(m.group(1))
    return ids


def analyze_event_youtube_performance(
    studio_root: Optional[Path] = None,
    *,
    event_id: Optional[str] = None,
    year: Optional[str] = None,
    today: Optional[dt.date] = None,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
    stats_by_video_id: Optional[dict[str, dict[str, Any]]] = None,
    youtube_service: Any = None,
    unlist_maturity_days: Optional[int] = None,
) -> dict[str, Any]:
    """
    Rank an event/season's published videos by YouTube engagement (`views + 15*likes + 25*comments`)
    to select **Season Best-Of Compilation** hero scenes AND surface mature (`>= 45d`) low-interest
    advisory `unlisted` archive candidates (never auto-unlisting without human confirmation).
    """
    root = (studio_root or get_studio_root()).resolve()
    eff_today = today or dt.date.today()
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()
    pol = _load_retention_policy()
    eff_unlist_days = int(unlist_maturity_days if unlist_maturity_days is not None else pol["unlist_review_maturity_days"])

    matched_projects: list[tuple[Path, Optional[dt.date], Optional[str], list[str]]] = []
    all_vid_ids: list[str] = []
    for cat_dir in _iter_catalog_projects(root, year=year):
        p_dt = parse_project_date(cat_dir)
        ev = resolve_project_event_id(cat_dir, p_dt, trip_rules=trip_rules)
        if event_id and ev != event_id and (not ev or not ev.endswith(event_id.strip("/"))):
            continue
        vids = _extract_project_youtube_ids(cat_dir)
        if not vids:
            continue
        matched_projects.append((cat_dir, p_dt, ev, vids))
        for v in vids:
            if v not in all_vid_ids:
                all_vid_ids.append(v)

    live_stats: dict[str, dict[str, Any]] = dict(stats_by_video_id or {})
    missing_ids = [v for v in all_vid_ids if v not in live_stats]
    if missing_ids:
        yt = youtube_service
        if yt is None:
            try:
                from agvs_core.youtube_pub import get_youtube_service

                yt = get_youtube_service()
            except Exception:
                yt = None
        if yt is not None:
            for i in range(0, len(missing_ids), 50):
                batch = missing_ids[i : i + 50]
                try:
                    resp = yt.videos().list(part="statistics,status,snippet", id=",".join(batch)).execute()
                    for item in resp.get("items", []):
                        st = item.get("statistics") or {}
                        status_d = item.get("status") or {}
                        snip = item.get("snippet") or {}
                        live_stats[item["id"]] = {
                            "views": int(st.get("viewCount", 0) or 0),
                            "likes": int(st.get("likeCount", 0) or 0),
                            "comments": int(st.get("commentCount", 0) or 0),
                            "privacy": str(status_d.get("privacyStatus") or "unlisted"),
                            "title": str(snip.get("title") or ""),
                        }
                except Exception:
                    pass

    ranked: list[dict[str, Any]] = []
    for cat_dir, p_dt, ev, vids in matched_projects:
        age_d = (eff_today - p_dt).days if p_dt else 0
        views = sum(int((live_stats.get(v) or {}).get("views", 0)) for v in vids)
        likes = sum(int((live_stats.get(v) or {}).get("likes", 0)) for v in vids)
        comments = sum(int((live_stats.get(v) or {}).get("comments", 0)) for v in vids)
        privacies = {str((live_stats.get(v) or {}).get("privacy") or "unknown") for v in vids}
        interest_score = round(views + 15.0 * likes + 25.0 * comments, 1)
        views_per_day = round(views / max(1, age_d), 2)

        hot_p = h_root / cat_dir.parent.name / cat_dir.name
        cold_p = c_root / cat_dir.parent.name / cat_dir.name
        is_hot_real = hot_p.exists() and not hot_p.is_symlink()
        has_hot_raw = is_hot_real and any(f.suffix.lower() in SUNSET_RAW_VIDEO_EXTS for f in hot_p.glob("*"))
        has_cold_raw = cold_p.exists() and any(f.suffix.lower() in SUNSET_RAW_VIDEO_EXTS for f in cold_p.glob("*"))
        raw_loc = "local_hot" if has_hot_raw else ("crucial_cold_ssd" if has_cold_raw else "purged")

        # Harvest top scenic climbs/descents from project_manifest.json for Best-Of compilation assembly
        swells: list[dict[str, Any]] = []
        man_p = cat_dir / "project_manifest.json"
        if man_p.exists():
            try:
                man = json.loads(man_p.read_text(encoding="utf-8"))
                swells = list((man.get("music_swell_opportunities") or [])[:3])
            except Exception:
                pass

        yt_meta: dict[str, Any] = {}
        try:
            yt_meta = json.loads((cat_dir / "youtube_metadata.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        release_tier = str(yt_meta.get("release_tier") or "main_feature").strip().lower()

        ranked.append(
            {
                "project_name": cat_dir.name,
                "event_id": ev,
                "age_days": age_d,
                "analytics_mature": age_d >= pol["min_analytics_maturity_days"],
                "video_ids": vids,
                "editions_count": len(vids),
                "privacy_states": sorted(privacies),
                "release_tier": release_tier,
                "views": views,
                "likes": likes,
                "comments": comments,
                "views_per_day": views_per_day,
                "interest_score": interest_score,
                "raw_footage_location": raw_loc,
                "best_of_swell_candidates": swells,
            }
        )

    ranked.sort(key=lambda r: (r["interest_score"], r["views"]), reverse=True)
    scores_sorted = sorted(r["interest_score"] for r in ranked if r["release_tier"] != "lab_exercise")
    median_score = scores_sorted[len(scores_sorted) // 2] if scores_sorted else 0.0

    top_cut_n = max(1, (len(ranked) + 1) // 2) if ranked else 0
    best_of_heroes = [
        r["project_name"]
        for r in ranked[:top_cut_n]
        if r["raw_footage_location"] in {"local_hot", "crucial_cold_ssd"} and r["interest_score"] > 0
    ]

    advisory_unlist_candidates: list[dict[str, Any]] = []
    for r in ranked:
        is_public = "public" in r["privacy_states"]
        is_option_b_flagship = r["editions_count"] >= 2
        if (
            is_public
            and not is_option_b_flagship
            and r["release_tier"] != "lab_exercise"
            and r["age_days"] >= eff_unlist_days
            and median_score > 0
            and r["interest_score"] < 0.35 * median_score
            and r["likes"] <= 1
            and r["comments"] == 0
        ):
            advisory_unlist_candidates.append(
                {
                    "project_name": r["project_name"],
                    "video_ids": r["video_ids"],
                    "age_days": r["age_days"],
                    "views": r["views"],
                    "interest_score": r["interest_score"],
                    "median_event_score": median_score,
                    "recommended_action": "refresh_title_and_thumbnail",
                    "reason": (
                        f"Live {r['age_days']}d (>= {eff_unlist_days}d evergreen buffer) with interest_score "
                        f"{r['interest_score']} (< 35% of median {median_score:.1f}) and <=1 like / 0 comments. "
                        f"Per YouTube Search & Discovery, quiet public videos do NOT penalize channel rankings — "
                        f"prefer refreshing title & composite thumbnail (`--set-thumbnail`) to lift back-catalog CTR rather than unlisting."
                    ),
                }
            )

    return {
        "event_filter": event_id,
        "year_filter": year,
        "evaluated_count": len(ranked),
        "min_analytics_maturity_days": pol["min_analytics_maturity_days"],
        "unlist_review_maturity_days": eff_unlist_days,
        "median_interest_score": median_score,
        "best_of_hero_projects": best_of_heroes,
        "packaging_refresh_candidates": advisory_unlist_candidates,
        "advisory_unlist_candidates": advisory_unlist_candidates,
        "ranked_videos": ranked,
    }


def apply_advisory_youtube_unlisting(
    candidates: list[dict[str, Any]],
    *,
    youtube_service: Any = None,
    confirm: bool = False,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Flip human-approved `>= 45d` low-interest candidates from `public` -> `unlisted` (preserving Strava/cross-links)."""
    out: list[dict[str, Any]] = []
    if not candidates:
        return out
    if not dry_run and not confirm:
        for cand in candidates:
            out.append({"project_name": cand["project_name"], "status": "requires_confirm", "video_ids": cand["video_ids"]})
        return out

    yt = youtube_service
    if not dry_run and yt is None:
        from agvs_core.youtube_pub import get_youtube_service

        yt = get_youtube_service()

    for cand in candidates:
        flipped: list[str] = []
        if not dry_run and yt is not None:
            for vid in cand.get("video_ids") or []:
                resp = yt.videos().list(part="status", id=vid).execute()
                items = resp.get("items") or []
                if not items:
                    continue
                st_obj = dict(items[0].get("status") or {})
                if st_obj.get("privacyStatus") == "public":
                    st_obj["privacyStatus"] = "unlisted"
                    yt.videos().update(part="status", body={"id": vid, "status": st_obj}).execute()
                    flipped.append(vid)
        out.append(
            {
                "project_name": cand["project_name"],
                "status": "dry_run_ready" if dry_run else "flipped_to_unlisted",
                "flipped_video_ids": cand.get("video_ids", []) if dry_run else flipped,
            }
        )
    return out


def scan_event_raw_corpus_for_best_of(
    studio_root: Optional[Path] = None,
    *,
    event_id: Optional[str] = None,
    year: Optional[str] = None,
    hot_root: Optional[Path] = None,
    cold_root: Optional[Path] = None,
    trip_rules: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    Scan 100% of raw `.MP4`/`.MOV` camera files across ALL folders of an event/season (both hot `~/Movies/`
    and cold `/Volumes/Crucial-4T/Movies/`, including CrashPlan-restored folders) using the latest AGVS v3.3+
    detectors—NOT merely recycling daily `Storyboard.md` / `timeline_spec.json` picks!

    Surfaces:
      - `unreleased_vault_gems`: Raw 4K clips, climbs, fast winding descents, high-power sprints, and
        multi-camera overlaps that were 0% used (`never_in_daily_cut: True`) in the original daily movie
        (e.g., scenes dropped for single-day runtime or filmed before newer AGVS capabilities existed).
    """
    from agvs_core.ingest_sync import detect_scenic_music_swell_opportunities

    root = (studio_root or get_studio_root()).resolve()
    h_root = (hot_root or get_hot_media_dir()).expanduser().resolve()
    c_root = (cold_root or get_cold_media_dir()).expanduser().resolve()

    vault_gems: list[dict[str, Any]] = []
    project_summaries: list[dict[str, Any]] = []
    total_raw_clips = 0
    total_unreleased_clips = 0

    for cat_dir in _iter_catalog_projects(root, year=year):
        p_dt = parse_project_date(cat_dir)
        ev = resolve_project_event_id(cat_dir, p_dt, trip_rules=trip_rules)
        if event_id and ev != event_id and (not ev or not ev.endswith(event_id.strip("/"))):
            continue

        hot_p = h_root / cat_dir.parent.name / cat_dir.name
        cold_p = c_root / cat_dir.parent.name / cat_dir.name
        raw_dir = hot_p if (hot_p.exists() and not hot_p.is_symlink()) else (cold_p if cold_p.exists() else None)

        used_by_file: dict[str, list[tuple[float, float]]] = {}
        spec_p = cat_dir / "timeline_spec.json"
        if spec_p.exists():
            try:
                sp = json.loads(spec_p.read_text(encoding="utf-8"))
                for c in sp.get("cuts") or []:
                    src_f = str(c.get("source") or "").strip()
                    s_in = float(c.get("src_in", 0.0) or 0.0)
                    dur = float(c.get("dur", 0.0) or 0.0)
                    if src_f:
                        used_by_file.setdefault(src_f, []).append((round(s_in, 2), round(s_in + dur, 2)))
                for dc in sp.get("dual_cam_composites") or []:
                    for k_src, k_in in (("source_a", "src_in_a"), ("source_b", "src_in_b")):
                        sf = str(dc.get(k_src) or "").strip()
                        si = float(dc.get(k_in, 0.0) or 0.0)
                        du = float(dc.get("dur", 0.0) or 0.0)
                        if sf:
                            used_by_file.setdefault(sf, []).append((round(si, 2), round(si + du, 2)))
            except Exception:
                pass

        man_items_by_name: dict[str, dict[str, Any]] = {}
        man_swells: list[dict[str, Any]] = []
        man_overlaps: list[dict[str, Any]] = []
        man_p = cat_dir / "project_manifest.json"
        if man_p.exists():
            try:
                man = json.loads(man_p.read_text(encoding="utf-8"))
                for it in (man.get("media_inventory") or man.get("files") or []):
                    if isinstance(it, dict) and it.get("filename"):
                        man_items_by_name[str(it["filename"])] = it
                man_swells = list(man.get("music_swell_opportunities") or [])
                man_overlaps = list(man.get("multi_camera_overlaps") or [])
            except Exception:
                pass

        if not man_swells and raw_dir is not None and man_items_by_name:
            gpx_files = sorted(raw_dir.glob("*.gpx")) + sorted(raw_dir.glob("*.GPX"))
            if gpx_files:
                try:
                    gpx_pts = parse_gpx_track(gpx_files[0])
                    man_swells = detect_scenic_music_swell_opportunities(
                        list(man_items_by_name.values()),
                        gpx_pts,
                        multi_camera_overlaps=man_overlaps,
                        min_window_s=35.0,
                        max_results=5,
                    )
                except Exception:
                    pass

        swell_by_clip = {str(sw.get("filename") or sw.get("clip") or ""): sw for sw in man_swells if isinstance(sw, dict)}
        overlap_clips = {
            str(ov.get(k) or "")
            for ov in man_overlaps
            if isinstance(ov, dict)
            for k in ("clip_a", "clip_b", "source_a", "source_b")
        }

        disk_videos: list[Path] = []
        if raw_dir is not None and raw_dir.exists():
            disk_videos = [
                f
                for f in sorted(raw_dir.iterdir())
                if f.is_file() and f.suffix.lower() in SUNSET_RAW_VIDEO_EXTS and not f.name.startswith(".")
            ]

        proj_unreleased = 0
        for vf in disk_videos:
            total_raw_clips += 1
            fn = vf.name
            used_spans = used_by_file.get(fn, [])
            it = man_items_by_name.get(fn) or {}
            ed_meta = it.get("editorial") if isinstance(it.get("editorial"), dict) else {}
            dur_s = float(it.get("duration_s", ed_meta.get("duration_s", 0.0)) or 0.0)
            max_mph = float(ed_meta.get("max_speed_mph", it.get("max_speed_mph", 0.0)) or 0.0)
            max_w = float(ed_meta.get("max_power_w", it.get("max_power_w", 0.0)) or 0.0)
            sw_hit = swell_by_clip.get(fn)
            has_multicam = fn in overlap_clips

            if not used_spans:
                total_unreleased_clips += 1
                proj_unreleased += 1
                reasons: list[str] = []
                if sw_hit:
                    reasons.append(f"v3.3_scenic_swell:{sw_hit.get('kind', 'scenic')}")
                if max_mph >= 25.0:
                    reasons.append(f"fast_descent_or_sprint:{max_mph:.0f}mph")
                if max_w >= 320.0:
                    reasons.append(f"power_surge:{max_w:.0f}W")
                if has_multicam:
                    reasons.append("180deg_multicam_overlap")
                if dur_s >= 45.0:
                    reasons.append(f"continuous_roll:{dur_s:.0f}s")
                if reasons or not man_items_by_name:
                    vault_gems.append(
                        {
                            "project_name": cat_dir.name,
                            "filename": fn,
                            "raw_path": str(vf),
                            "duration_s": round(dur_s, 1),
                            "never_in_daily_cut": True,
                            "max_speed_mph": round(max_mph, 1),
                            "max_power_w": round(max_w, 0),
                            "reasons": reasons or ["unreleased_raw_clip"],
                        }
                    )

        project_summaries.append(
            {
                "project_name": cat_dir.name,
                "raw_dir": str(raw_dir) if raw_dir else None,
                "raw_video_count": len(disk_videos),
                "unreleased_clip_count": proj_unreleased,
                "retroactive_swell_count": len(man_swells),
            }
        )

    return {
        "event_filter": event_id,
        "projects_scanned": len(project_summaries),
        "total_raw_clips": total_raw_clips,
        "total_unreleased_clips": total_unreleased_clips,
        "unreleased_vault_gems": vault_gems,
        "projects": project_summaries,
    }


def audit_studio_storage_hygiene(
    studio_root: Optional[Path] = None,
    *,
    year: Optional[str] = None,
    project: Optional[str] = None,
) -> dict[str, Any]:
    """Scan `04_Project_Catalog/` and report Google Drive recipe-vs-transient MB + space-pressure & event status."""
    root = (studio_root or get_studio_root()).resolve()
    rows: list[dict[str, Any]] = []
    total_recipe_mb = 0.0
    total_gdrive_transient_mb = 0.0
    for cat_dir in _iter_catalog_projects(root, year=year, project=project):
        cls = classify_catalog_project_files(cat_dir)
        pub = verify_project_publish_completion(cat_dir, studio_root=root)
        p_date = parse_project_date(cat_dir)
        age_d = (dt.date.today() - p_date).days if p_date else None
        ev_id = resolve_project_event_id(cat_dir, p_date)
        total_recipe_mb += cls["recipe_mb"]
        total_gdrive_transient_mb += cls["transient_mb"]
        rows.append({
            "project_name": cat_dir.name,
            "year": cat_dir.parent.name,
            "event_id": ev_id,
            "age_days": age_d,
            "published_ready": pub["ready_to_clean"],
            "recipe_mb": cls["recipe_mb"],
            "gdrive_transient_mb": cls["transient_mb"],
            "transient_items": [p.name for p in cls["transient_entries"]],
        })
    return {
        "storage_pressure": evaluate_storage_pressure(root),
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
    p_evac.add_argument("--purge-recent-scratch", action="store_true", help="Purge rather than evacuate build scratch even for <14d / active-event published projects")
    p_evac.add_argument("--dry-run", action="store_true", help="Report actions without modifying files")

    p_imp = sub.add_parser("import-stills", help="Import keeper .HEIC/RAW/still originals into ~/Pictures/<YEAR>/<Event_or_Trip> + Lightroom Classic")
    p_imp.add_argument("--year", help="Filter by 4-digit year")
    p_imp.add_argument("--project", help="Filter by exact project folder name")
    p_imp.add_argument("--event-folder", help="Explicit event/trip subfolder (e.g. '2026/2026-12-Palm_Springs')")
    p_imp.add_argument("--collection", help="Optional additional Lightroom collection name")
    p_imp.add_argument("--open-lr", action="store_true", help="Bring Adobe Lightroom Classic to the foreground for manual cull & 16:9 crop review")
    p_imp.add_argument("--force-reimport", action="store_true", help="Bypass tombstone ledger to re-import stills previously culled/deleted from Lightroom")
    p_imp.add_argument("--burst-window-s", type=float, default=2.5, help="Burst deduplication window in seconds (default: 2.5)")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview keeper selection & GPX geotags without importing")

    p_life = sub.add_parser("lifecycle", help="Run Stage A (immediate purge + optional 4K master archive), Stage B (>45d cold SSD tier), and/or Stage C (>365d space-pressure sunset)")
    p_life.add_argument("--stage", choices=["a", "b", "c", "all"], default="a", help="Lifecycle stage(s) to execute (default: a)")
    p_life.add_argument("--year", help="Filter by 4-digit year")
    p_life.add_argument("--project", help="Filter by exact project folder name")
    p_life.add_argument("--tier-after-days", type=int, default=45, help="Stage B hot->cold SSD threshold in days (default: 45)")
    p_life.add_argument("--sunset-after-days", type=int, default=365, help="Stage C cold video sunset threshold in days (default: 365)")
    p_life.add_argument("--scratch-retention-days", type=int, default=DEFAULT_OFFLINE_SCRATCH_RETENTION_DAYS, help="Days to retain Cache_And_Previews/build/ for offline FilmCraft playback (default: 14, plus active event)")
    p_life.add_argument("--purge-recent-scratch", action="store_true", help="Force Stage A to purge Cache_And_Previews/build/ even for <14d / active-event projects")
    p_life.add_argument("--allow-latest-event", action="store_true", help="Allow offloading/sunsetting projects inside the latest major event")
    p_life.add_argument("--force-without-pressure", action="store_true", help="Override Stage C cold-SSD space-pressure threshold")
    p_life.add_argument("--confirm-sunset", action="store_true", help="Explicit confirmation required for Stage C raw video deletion")
    p_life.add_argument("--dry-run", action="store_true", help="Preview freed space without deleting or moving files")

    p_off = sub.add_parser("offload-event", help="Offload completed prior events/seasons intact to /Volumes/Crucial-4T/Movies/ with whole-folder symlinks")
    p_off.add_argument("--event", help="Specific event ID to offload (e.g. '2026/2026-09-Mallorca'); omit to offload all completed prior events")
    p_off.add_argument("--include-latest-event", action="store_true", help="Also allow offloading the latest major event to external SSD")
    p_off.add_argument("--dry-run", action="store_true", help="Preview MB to offload without moving files")

    p_ln = sub.add_parser("link-cold", help="Create 1 whole-folder symlink in ~/Movies/<YEAR>/ for each project on /Volumes/Crucial-4T/Movies/<YEAR>/")
    p_ln.add_argument("--year", help="Filter by 4-digit year (e.g. 2026)")
    p_ln.add_argument("--include-incomplete", action="store_true", help="Also symlink folders whose CrashPlan restore is incomplete")
    p_ln.add_argument("--dry-run", action="store_true", help="Preview folder symlinks without modifying ~/Movies/")

    p_bo = sub.add_parser("best-of", help="Rank an event/season's videos via YouTube stats + re-mine full raw corpus for Best-Of compilations")
    p_bo.add_argument("--event", help="Event/season ID (e.g. '2026/2026-12-Palm_Springs' or '2026/2026-09-Mallorca')")
    p_bo.add_argument("--year", help="Filter by 4-digit year (e.g. 2026)")
    p_bo.add_argument("--mine-raw", action="store_true", help="Re-scan 100% of raw .MP4/.MOV folders across the event to surface Unreleased Vault Gems excluded from daily cuts")
    p_bo.add_argument("--apply-unlisted", action="store_true", help="Flip >=45d advisory low-interest public videos to unlisted (requires --confirm)")
    p_bo.add_argument("--confirm", action="store_true", help="Confirm flipping advisory low-interest videos to unlisted")
    p_bo.add_argument("--dry-run", action="store_true", help="Preview unlisting without calling YouTube update")

    p_praw = sub.add_parser("purge-raw", help="Space-pressure-gated raw camera footage purge (protects latest event & requires >=30d analytics maturity)")
    p_praw.add_argument("--year", help="Filter by 4-digit year")
    p_praw.add_argument("--project", help="Filter by exact project folder name")
    p_praw.add_argument("--grace-days", type=int, default=30, help="YouTube analytics maturity grace window in days (default: 30)")
    p_praw.add_argument("--allow-latest-event", action="store_true", help="Override latest-event Best-Of protection")
    p_praw.add_argument("--force-without-pressure", action="store_true", help="Allow purging even when Mac SSD has >= 120 GB free")
    p_praw.add_argument("--confirm", action="store_true", help="Confirm deletion of raw .MP4/.MOV camera rolls")
    p_praw.add_argument("--dry-run", action="store_true", help="Preview reclaimable GB without deleting files")

    args = parser.parse_args(argv)
    root = get_studio_root()

    if args.command == "status":
        res = audit_studio_storage_hygiene(root, year=args.year, project=args.project)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if args.command == "link-cold":
        res = link_cold_folders_to_hot(
            year=args.year,
            studio_root=root,
            include_incomplete=args.include_incomplete,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if args.command == "best-of":
        res = analyze_event_youtube_performance(root, event_id=args.event, year=args.year)
        if args.mine_raw:
            res["raw_corpus_vault"] = scan_event_raw_corpus_for_best_of(root, event_id=args.event, year=args.year)
        if args.apply_unlisted:
            res["unlist_actions"] = apply_advisory_youtube_unlisting(
                res["advisory_unlist_candidates"],
                confirm=args.confirm,
                dry_run=args.dry_run,
            )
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
                    purge_recent_scratch=args.purge_recent_scratch,
                    dry_run=args.dry_run,
                )
            )
    elif args.command == "import-stills":
        active_lr = find_active_lightroom_catalog()
        eff_lrcat = active_lr[0] if active_lr else None
        existing_by_folder: dict[str, set[str]] = {}

        def _folder_existing(dest_d: Path) -> set[str]:
            key = dest_d.name
            if key not in existing_by_folder:
                existing_by_folder[key] = _query_lrcat_existing_filenames(
                    eff_lrcat,
                    folder_filter=key,
                )
            return existing_by_folder[key]

        batch_tombstones = set() if args.force_reimport else load_lightroom_imported_stills_ledger(root)
        if not args.dry_run and projects:
            # Pre-stage copies into target event/trip folders so each folder-level `import_photos` sees the complete batch
            pre_existing_by_folder: dict[str, set[str]] = {}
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
                pre_existing = pre_existing_by_folder.setdefault(dest_dir.name, set(_folder_existing(dest_dir)))
                rec_seen = set() if args.force_reimport else _load_project_receipt_reviewed_filenames(cat_p)
                new_k = []
                for k in keepers:
                    fn_low = k["filename"].lower()
                    k_tkeys = build_still_tombstone_keys(cat_p.name, dest_dir, k["filename"], k.get("size_bytes"))
                    if fn_low in pre_existing or k["stem"] in pre_existing:
                        continue
                    if not args.force_reimport and (
                        fn_low in rec_seen or k["stem"] in rec_seen or any(tk in batch_tombstones for tk in k_tkeys)
                    ):
                        continue
                    new_k.append(k)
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
                    p_dt_i = parse_project_date(cat_p) or dt.date.today()
                    dest_d_i, _ = resolve_lightroom_event_folder(cat_p, p_dt_i, event_folder=args.event_folder)
                    res_item = import_project_keeper_stills_to_lightroom(
                        cat_p,
                        event_folder=args.event_folder,
                        existing_catalog_names=_folder_existing(dest_d_i),
                        collection_name=args.collection,
                        reset_review_collection=(not reset_done),
                        open_lightroom_for_review=False,
                        force_reimport=args.force_reimport,
                        studio_root=root,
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
                p_dt_i = parse_project_date(cat_p) or dt.date.today()
                dest_d_i, _ = resolve_lightroom_event_folder(cat_p, p_dt_i, event_folder=args.event_folder)
                results.append(
                    import_project_keeper_stills_to_lightroom(
                        cat_p,
                        event_folder=args.event_folder,
                        existing_catalog_names=_folder_existing(dest_d_i),
                        collection_name=args.collection,
                        reset_review_collection=(idx == 0),
                        open_lightroom_for_review=(args.open_lr and idx == len(projects) - 1),
                        force_reimport=args.force_reimport,
                        studio_root=root,
                        burst_window_s=args.burst_window_s,
                        dry_run=args.dry_run,
                    )
                )
    elif args.command == "lifecycle":
        stages = ("a", "b", "c") if args.stage == "all" else (args.stage,)
        for cat_p in projects:
            if "a" in stages:
                results.append(
                    stage_a_purge_published_transients(
                        cat_p,
                        studio_root=root,
                        scratch_retention_days=args.scratch_retention_days,
                        protect_latest_event=(not args.allow_latest_event),
                        purge_recent_scratch=args.purge_recent_scratch,
                        dry_run=args.dry_run,
                    )
                )
            if "b" in stages:
                results.append(
                    stage_b_tier_hot_to_cold_ssd(
                        cat_p,
                        tier_after_days=args.tier_after_days,
                        studio_root=root,
                        allow_latest_event=args.allow_latest_event,
                        dry_run=args.dry_run,
                    )
                )
            if "c" in stages:
                results.append(
                    stage_c_sunset_cold_raw_video(
                        cat_p,
                        sunset_after_days=args.sunset_after_days,
                        studio_root=root,
                        allow_latest_event=args.allow_latest_event,
                        enforce_space_pressure=(not args.force_without_pressure),
                        confirm_sunset=args.confirm_sunset,
                        dry_run=args.dry_run,
                    )
                )
    elif args.command == "offload-event":
        for cat_p in projects:
            p_dt = parse_project_date(cat_p)
            ev = resolve_project_event_id(cat_p, p_dt)
            if args.event and ev != args.event and (not ev or not ev.endswith(args.event.strip("/"))):
                continue
            results.append(
                stage_b_tier_hot_to_cold_ssd(
                    cat_p,
                    tier_after_days=0,
                    studio_root=root,
                    allow_latest_event=bool(args.include_latest_event or args.event),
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
                    allow_latest_event=args.allow_latest_event,
                    enforce_space_pressure=(not args.force_without_pressure),
                    confirm_purge=args.confirm,
                    dry_run=args.dry_run,
                )
            )

    print(json.dumps({"count": len(results), "results": results}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
