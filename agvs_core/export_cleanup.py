"""
agvs_core/export_cleanup.py
Automatic Post-Publish Export Cleanup Engine.

Enforces the Studio Post-Upload Cleanup Law:
Once a project is verified live on BOTH YouTube and Flickr (or YouTube + explicit Flickr skip),
temporary rendered `.mp4`/`.mov`/`.srt` files in `~/Movies/Exports/<YEAR>/` are automatically deleted
to reclaim SSD space, while strictly preserving `04_Project_Catalog/<YEAR>/<project>/` (`.fcproj`,
`Storyboard.md`, `timeline_spec.json`, `.srt` captions, and thumbnails) and raw camera media.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import get_exports_dir, get_studio_root

EXPORT_MEDIA_SUFFIXES = {".mp4", ".mov", ".m4v", ".srt"}


def _load_jsonl_projects(jsonl_path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if not jsonl_path.exists():
        return records
    for raw_line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            pname = str(obj.get("project_name") or "").strip()
            if pname:
                records[pname] = obj
        except Exception:
            continue
    return records


def _is_flickr_explicitly_skipped(cat_dir: Path, meta: dict[str, Any]) -> bool:
    fl_choice = str(meta.get("flickr_publishing") or meta.get("flickr_mode") or "").strip().lower()
    if fl_choice in {"skip", "none", "false", "disabled", "no"}:
        return True

    # Mutually-exclusive secondary RU rule:
    # - `option_b` uploads Primary + Secondary (`EN` + `RU`) directly to YouTube -> Flickr is dropped entirely!
    # - `en_only` / `lab_exercise` has no Flickr secondary upload either.
    pub_mode = str(meta.get("publishing_mode") or "").strip().lower()
    rel_tier = str(meta.get("release_tier") or "").strip().lower()
    pub_eds = meta.get("published_editions")
    if pub_mode in {"option_b", "en_only", "single_en"} or rel_tier == "lab_exercise":
        return True
    if isinstance(pub_eds, dict) and pub_eds.get("ru"):
        return True

    spec_p = cat_dir / "timeline_spec.json"
    if spec_p.exists():
        try:
            sp = json.loads(spec_p.read_text(encoding="utf-8"))
            sp_pub = str(sp.get("publishing_mode") or "").strip().lower()
            sp_fl = str(sp.get("flickr_publishing") or sp.get("flickr_mode") or "").strip().lower()
            sp_rt = str(sp.get("release_tier") or "").strip().lower()
            if sp_fl in {"skip", "none", "false", "disabled", "no"}:
                return True
            if sp_pub in {"option_b", "en_only", "single_en"} or sp_rt == "lab_exercise":
                return True
        except Exception:
            pass

    sb_path = cat_dir / "Storyboard.md"
    if sb_path.exists():
        sb_text = sb_path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"flickr_publishing\s*:\s*[\"']?(?:skip|none|false)[\"']?", sb_text, re.IGNORECASE):
            return True
        if re.search(r"publishing_mode\s*:\s*[\"']?(?:option_b|en_only|single_en)[\"']?", sb_text, re.IGNORECASE):
            return True
        if re.search(r"release_tier\s*:\s*[\"']?lab_exercise[\"']?", sb_text, re.IGNORECASE):
            return True
    return False


def match_project_export_files(exports_year_dir: Path, project_name: str) -> list[Path]:
    """
    Strictly matches export artifacts belonging to `project_name` without colliding
    with longer sibling prefixes (e.g., `2026-11-16_Nina_Zumba` vs `2026-11-16_Nina_Zumba_Extra`).
    Matches `<project>.mp4`, `<project>_RU.mp4`, `<project>_RU_1080p.mp4`, `<project>.en_US.srt`, etc.
    """
    if not exports_year_dir.exists():
        return []
    matched: list[Path] = []
    known_edition_prefixes = (
        "_RU",
        "_UA",
        "_ES",
        "_EN",
        "_DE",
        "_FR",
        "_IT",
        "_1080p",
        "_4K",
        "_voice_audition",
    )
    for entry in sorted(exports_year_dir.iterdir()):
        if not entry.is_file() or entry.suffix.lower() not in EXPORT_MEDIA_SUFFIXES:
            continue
        name = entry.name
        if not name.startswith(project_name):
            continue
        tail = name[len(project_name) :]
        if tail == entry.suffix or tail.startswith("."):
            matched.append(entry)
        elif any(tail.startswith(pfx) for pfx in known_edition_prefixes):
            matched.append(entry)
    return matched


def verify_project_publish_completion(
    cat_dir: Path,
    studio_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Checks YouTube + Flickr completion across `youtube_metadata.json` and `00_Archive_Indexes/`."""
    root = studio_root or get_studio_root()
    project_name = cat_dir.name
    meta_path = cat_dir / "youtube_metadata.json"
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    yt_idx = _load_jsonl_projects(root / "00_Archive_Indexes" / "youtube_motion_index.jsonl")
    fl_idx = _load_jsonl_projects(root / "00_Archive_Indexes" / "flickr_motion_index.jsonl")

    yt_url = meta.get("published_youtube_url")
    if not yt_url and meta.get("published_video_id"):
        yt_url = f"https://www.youtube.com/watch?v={meta['published_video_id']}"
    if not yt_url and project_name in yt_idx:
        yt_url = yt_idx[project_name].get("url")

    fl_url = meta.get("published_flickr_url")
    if not fl_url and project_name in fl_idx:
        fl_url = fl_idx[project_name].get("flickr_url")

    flickr_skipped = _is_flickr_explicitly_skipped(cat_dir, meta)
    yt_ok = bool(yt_url)
    flickr_ok = bool(fl_url) or flickr_skipped

    return {
        "project_name": project_name,
        "yt_ok": yt_ok,
        "flickr_ok": flickr_ok,
        "flickr_skipped": flickr_skipped,
        "ready_to_clean": bool(yt_ok and flickr_ok),
        "youtube_url": yt_url,
        "flickr_url": fl_url,
    }


def cleanup_verified_project_exports(
    cat_dir: Path,
    exports_dir: Optional[Path] = None,
    studio_root: Optional[Path] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Deletes rendered export files in `~/Movies/Exports/<YEAR>/` for `cat_dir` ONLY if
    both YouTube and Flickr publishing are verified complete (or Flickr explicitly skipped).
    """
    cat_dir = cat_dir.expanduser().resolve()
    year = cat_dir.parent.name
    target_exports_dir = (exports_dir or (get_exports_dir() / year)).expanduser().resolve()
    status = verify_project_publish_completion(cat_dir, studio_root=studio_root)
    files = match_project_export_files(target_exports_dir, cat_dir.name)
    bytes_total = sum(f.stat().st_size for f in files if f.exists())
    mb_total = round(bytes_total / (1024 * 1024), 1)

    result = {
        **status,
        "export_files": [f.name for f in files],
        "freed_mb": 0.0,
        "candidate_mb": mb_total,
        "deleted": False,
        "dry_run": dry_run,
    }

    if not status["ready_to_clean"] or not files:
        return result

    if not dry_run:
        for f in files:
            f.unlink(missing_ok=True)
        meta_path = cat_dir / "youtube_metadata.json"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if status["youtube_url"] and not meta.get("published_youtube_url"):
                    meta["published_youtube_url"] = status["youtube_url"]
                if status["flickr_url"] and not meta.get("published_flickr_url"):
                    meta["published_flickr_url"] = status["flickr_url"]
                meta["exports_cleaned_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                meta["exports_freed_mb"] = mb_total
                meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            except Exception:
                pass
        print(
            f"[Export Cleanup] Freed {mb_total:,.1f} MB ({len(files)} files) for {cat_dir.name} "
            f"(YT + {'Flickr skip' if status['flickr_skipped'] else 'Flickr'} verified)."
        )

    result["freed_mb"] = mb_total
    result["deleted"] = not dry_run
    return result


def cleanup_all_verified_exports(
    year: str = "2026",
    studio_root: Optional[Path] = None,
    exports_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Scans `04_Project_Catalog/<year>/*` and cleans up exports for all fully published projects."""
    root = studio_root or get_studio_root()
    cat_year_dir = root / "04_Project_Catalog" / year
    if not cat_year_dir.exists():
        return []
    reports: list[dict[str, Any]] = []
    for p in sorted(cat_year_dir.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            reports.append(
                cleanup_verified_project_exports(
                    p,
                    exports_dir=exports_dir,
                    studio_root=root,
                    dry_run=dry_run,
                )
            )
    return reports


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Clean up ~/Movies/Exports MP4s for verified YT+Flickr published projects.")
    parser.add_argument("--year", default="2026", help="Catalog/Exports year (default: 2026)")
    parser.add_argument("--project-dir", help="Optional single catalog project directory")
    parser.add_argument("--dry-run", action="store_true", help="Preview files to delete without removing them")
    args = parser.parse_args(argv)

    if args.project_dir:
        res = cleanup_verified_project_exports(Path(args.project_dir), dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    reports = cleanup_all_verified_exports(year=args.year, dry_run=args.dry_run)
    total_mb = sum(r["freed_mb"] for r in reports)
    protected = [r for r in reports if r["export_files"] and not r["ready_to_clean"]]
    print(f"\n=== Post-Publish Export Cleanup Summary ({args.year}{', DRY-RUN' if args.dry_run else ''}) ===")
    print(f"Total space {'reclaimable' if args.dry_run else 'reclaimed'}: {total_mb / 1024:.2f} GB ({total_mb:,.1f} MB)")
    if protected:
        print("\nProtected (kept because YouTube and/or Flickr upload is still pending):")
        for r in protected:
            missing = []
            if not r["yt_ok"]:
                missing.append("YouTube")
            if not r["flickr_ok"]:
                missing.append("Flickr")
            print(f"  - {r['project_name']} ({r['candidate_mb']:,.1f} MB kept — awaiting {', '.join(missing)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
