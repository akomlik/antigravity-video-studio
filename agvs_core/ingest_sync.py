"""
agvs_core/ingest_sync.py
Media discovery, BleeqUP Ranger AI sync integration, HEIC->JPEG upright bake,
ExifTool ISO-8601 UTC + GPS probing, calibration-clock detection,
non-destructive Storyboard.md synchronization, and manifest generation.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional, Union
from zoneinfo import ZoneInfo

from ranger_sync.models import MediaKind
from ranger_sync.parser import classify_filename

from agvs_core.config import (
    STUDIO_ROOT,
    apply_background_media_qos,
    find_binary,
    get_local_media_workers,
    get_studio_root,
)
from agvs_core.telemetry_gpx import haversine_m, parse_gpx_with_summary, select_primary_ride_gpx

_CALIBRATION_FILENAME_PATTERNS = ("bigclock", "clock_sync", "calib", "time_sync")


def has_bleequp_files(project_dir: Path) -> bool:
    """Detects BleeqUP Ranger AI media using `ranger_sync.parser.classify_filename` (Epoch 1.8B+ safe)."""
    if not project_dir.exists():
        return False
    for entry in project_dir.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        res = classify_filename(entry.name)
        if res is not None and res[0] in (
            MediaKind.BLEEQUP_PHOTO,
            MediaKind.BLEEQUP_VIDEO,
            MediaKind.BLEEQUP_AI_MOTION,
            MediaKind.BLEEQUP_AI_VIDEO,
        ):
            return True
    return False


def is_bleequp_filename(filename: str) -> bool:
    """True when `filename` matches a BleeqUP raw or AI filename pattern (13-digit epoch safe across 2027+)."""
    res = classify_filename(filename)
    return res is not None and res[0] != MediaKind.REFERENCE_IPHONE


def is_calibration_clock_filename(filename: str, extra_calibration_files: Optional[set[str]] = None) -> bool:
    """Detects clock-sync reference photos (e.g. bigclock.app shots or explicit `--mark-calibration` files)."""
    low = filename.lower()
    if extra_calibration_files and low in {f.lower() for f in extra_calibration_files}:
        return True
    return any(pat in low for pat in _CALIBRATION_FILENAME_PATTERNS)


def parse_iso6709(iso_str: str) -> tuple[Optional[float], Optional[float]]:
    """Parses Apple QuickTime ISO6709 location string (e.g. '+39.7707+003.0230+028.000/') into (lat, lon)."""
    if not iso_str:
        return None, None
    m = re.match(r"^([+-]\d+\.\d+)([+-]\d+\.\d+)", iso_str.strip())
    if m:
        return round(float(m.group(1)), 5), round(float(m.group(2)), 5)
    return None, None


def parse_media_utc(
    item_or_str: Union[dict[str, Any], str, None],
    gpx_points: Optional[list[dict[str, Any]]] = None,
) -> Optional[dt.datetime]:
    """
    Parses either a manifest item dict or raw timestamp string into a timezone-aware UTC `datetime`.
    Handles ISO-8601 (`Z`, `+0100`, `+01:00`), EXIF (`YYYY:MM:DD HH:MM:SS`), and BleeqUP 13-digit epochs.
    """
    if item_or_str is None:
        return gpx_points[0]["time"] if gpx_points else None

    if isinstance(item_or_str, str):
        fname = ""
        raw = item_or_str.strip()
    else:
        fname = str(item_or_str.get("filename") or "")
        raw = str(item_or_str.get("creation_time_utc") or "").strip()

    m_epoch = re.search(r"(?:VIDEO|IMG)_(\d{13})\b", fname, re.IGNORECASE)
    epoch_dt = (
        dt.datetime.fromtimestamp(int(m_epoch.group(1)) / 1000.0, tz=dt.timezone.utc)
        if m_epoch
        else None
    )

    if raw:
        norm = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", raw.replace("Z", "+00:00"))
        if re.match(r"^\d{4}:\d{2}:\d{2}\s+\d{2}:\d{2}:\d{2}", norm):
            norm = norm[:10].replace(":", "-") + "T" + norm[11:]
        try:
            parsed = dt.datetime.fromisoformat(norm)
            if parsed.tzinfo is None:
                if gpx_points:
                    lat0, lon0 = gpx_points[0]["lat"], gpx_points[0]["lon"]
                    if 35.0 <= lat0 <= 45.0 and -10.0 <= lon0 <= 15.0:
                        return parsed.replace(tzinfo=ZoneInfo("Europe/Madrid")).astimezone(dt.timezone.utc)
                    if 32.0 <= lat0 <= 42.0 and -125.0 <= lon0 <= -114.0:
                        return parsed.replace(tzinfo=ZoneInfo("America/Los_Angeles")).astimezone(dt.timezone.utc)
                return parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc)
        except ValueError:
            pass

    if epoch_dt is not None:
        return epoch_dt
    if gpx_points:
        return gpx_points[0]["time"]
    return None if isinstance(item_or_str, str) else dt.datetime.now(dt.timezone.utc)


def probe_still_exif(filepath: Path) -> dict[str, Any]:
    """Probes still-photo width, height, ISO-8601 UTC timestamp, camera TZ offset, and GPS via ExifTool (with sips fallback)."""
    result: dict[str, Any] = {
        "width": 0,
        "height": 0,
        "creation_time_utc": None,
        "camera_tz_offset": None,
        "qt_lat": None,
        "qt_lon": None,
    }
    exiftool_bin = find_binary("exiftool", required=False)
    if exiftool_bin:
        proc = subprocess.run(
            [
                exiftool_bin,
                "-json",
                "-n",
                "-ImageWidth",
                "-ImageHeight",
                "-SubSecDateTimeOriginal",
                "-DateTimeOriginal",
                "-OffsetTimeOriginal",
                "-CreateDate",
                "-GPSLatitude",
                "-GPSLongitude",
                str(filepath),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                meta = json.loads(proc.stdout)[0]
                result["width"] = int(meta.get("ImageWidth") or 0)
                result["height"] = int(meta.get("ImageHeight") or 0)
                lat, lon = meta.get("GPSLatitude"), meta.get("GPSLongitude")
                if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                    result["qt_lat"] = round(float(lat), 5)
                    result["qt_lon"] = round(float(lon), 5)
                tz_off = str(meta.get("OffsetTimeOriginal") or "").strip()
                if tz_off:
                    result["camera_tz_offset"] = tz_off
                raw_dt = (
                    meta.get("SubSecDateTimeOriginal")
                    or meta.get("DateTimeOriginal")
                    or meta.get("CreateDate")
                )
                if raw_dt:
                    s_dt = str(raw_dt).strip()
                    if tz_off and not re.search(r"(Z|[+-]\d{2}:?\d{2})$", s_dt):
                        s_dt = f"{s_dt}{tz_off}"
                    dt_utc = parse_media_utc(s_dt)
                    if dt_utc is not None:
                        result["creation_time_utc"] = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                pass

    if not result["width"] or not result["height"]:
        sips_bin = find_binary("sips", required=False)
        if sips_bin:
            proc = subprocess.run(
                [sips_bin, "-g", "pixelWidth", "-g", "pixelHeight", "-g", "creation", str(filepath)],
                capture_output=True,
                text=True,
                check=False,
            )
            for line in proc.stdout.splitlines():
                if "pixelWidth:" in line:
                    result["width"] = int(line.split(":")[-1].strip())
                elif "pixelHeight:" in line:
                    result["height"] = int(line.split(":")[-1].strip())
                elif "creation:" in line and not result["creation_time_utc"]:
                    raw_c = line.split("creation:")[-1].strip()
                    if raw_c and raw_c != "<nil>":
                        dt_utc = parse_media_utc(raw_c)
                        if dt_utc is not None:
                            result["creation_time_utc"] = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return result


def classify_video_source_device(filepath: Path, width: int, height: int, format_tags: dict[str, Any]) -> str:
    """Classifies video source device without mislabeling generic 1080p AI/YouTube MP4s as BleeqUP."""
    make = (
        str(format_tags.get("com.apple.quicktime.make") or "")
        + " "
        + str(format_tags.get("encoder") or "")
    ).lower()
    if "apple" in make or filepath.suffix.lower() == ".mov":
        return "iPhone_15_Pro"
    if "dji" in make or filepath.name.upper().startswith("DJI_"):
        return "DJI_Osmo_Action_5_Pro"
    if "bleequp" in make or is_bleequp_filename(filepath.name) or (width, height) in (
        (2880, 1620),
        (1620, 2880),
        (3200, 1800),
        (1800, 3200),
    ):
        return "BleeqUP_Ranger_AI"
    return "unknown"


def sync_storyboard_non_destructive(
    project_dir: Path,
    catalog_dir: Path,
    genre: str = "cycling_ride",
    media_items: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, str]:
    """
    Synchronizes `Storyboard.md` between `project_dir` and `catalog_dir` non-destructively:
    - Never overwrites a rich/newer `catalog_dir/Storyboard.md` with a stale stub from `project_dir`!
    - Back-syncs `catalog_dir/Storyboard.md` -> `project_dir/Storyboard.md` when the catalog copy is authoritative.
    """
    catalog_dir.mkdir(parents=True, exist_ok=True)
    raw_sb = project_dir / "Storyboard.md"
    cat_sb = catalog_dir / "Storyboard.md"

    if cat_sb.exists():
        if not raw_sb.exists():
            shutil.copy2(cat_sb, raw_sb)
            return "Storyboard.md", "existing_catalog"
        cat_stat = cat_sb.stat()
        raw_stat = raw_sb.stat()
        if cat_stat.st_size >= raw_stat.st_size or cat_stat.st_mtime >= raw_stat.st_mtime:
            if cat_sb.read_bytes() != raw_sb.read_bytes():
                shutil.copy2(cat_sb, raw_sb)
            return "Storyboard.md", "preserved_catalog"
        shutil.copy2(raw_sb, cat_sb)
        return "Storyboard.md", "updated_from_raw"

    status = "existing"
    if not raw_sb.exists():
        status = "created_skeleton_needs_refinement"
        items = media_items or []
        lines = [
            f"# Storyboard: {project_dir.name}",
            f"- **Detected Genre:** `{genre}`",
            f"- **Total Media Files:** {len(items)}",
            "- **Status:** `DRAFT — Awaiting AI Visual Inspection & User Story Refinement`",
            "",
            "## 1. Story Premise & Highlights",
            "- *[Add story notes or refine interactively via `/storyboard`]*",
            "",
            "## 1b. Complete 3-Tier Thought-Line & Scene Selection Table (`Short YT` / `Medium Compromise` / `Full Documentary`)",
            "| ID | Thought Line / Candidate Scene (`transcript.md #range` & camera) | Short (`YT Performance`) | Medium (`Recommended Compromise`) | Full Set (`Documentary`) | Editorial Rationale |",
            "| :---: | :--- | :---: | :---: | :---: | :--- |",
            "| `TL-01` | *[Map 100% of `transcript.md` utterances & visual anchors across all 3 tiers via `/storyboard`]* | `TBD` | `TBD` | `TBD` | `TBD` |",
            "| **TOTAL** | **Projected Movie Runtime Across All 3 Cut Tiers** | **`TBD`** | **`TBD` ⭐** | **`TBD`** | **Pick 1 tier or mix rows** |",
            "",
            "## 2. Scene-by-Scene Storyboard (`Scene 00` -> `Scene N`)",
            "- **Scene 01 (Opening):** *[Pending visual inspection]*",
            "",
            "## 3. Chronological Media & GPS Log",
        ]
        for m in items:
            gps_str = f" (GPS: {m['qt_lat']}, {m['qt_lon']})" if m.get("qt_lat") else ""
            dur_str = f" [{m.get('duration_s', 0)}s]" if m.get("media_type") == "video" else " [Still]"
            lines.append(f"- `{m['filename']}` — `{m.get('creation_time_utc')}`{dur_str}{gps_str}")
        raw_sb.write_text("\n".join(lines) + "\n", encoding="utf-8")

    shutil.copy2(raw_sb, cat_sb)
    return "Storyboard.md", status


def convert_heic_to_jpg(project_dir: Path) -> None:
    """Converts iPhone .HEIC stills to .jpg, bakes upright pixel orientation (Orientation=1), and preserves EXIF dates."""
    exiftool_bin = find_binary("exiftool", required=False)
    sips_bin = find_binary("sips", required=False) or "sips"

    for heic in list(project_dir.glob("*.HEIC")) + list(project_dir.glob("*.heic")):
        jpg_out = heic.with_suffix(".jpg")
        needs_exif_sync = False
        if not jpg_out.exists():
            subprocess.run(
                [sips_bin, "-s", "format", "jpeg", "-s", "formatOptions", "95", str(heic), "--out", str(jpg_out)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            needs_exif_sync = True
        elif abs(jpg_out.stat().st_mtime - heic.stat().st_mtime) > 2.0:
            needs_exif_sync = True

        if needs_exif_sync and jpg_out.exists() and exiftool_bin:
            subprocess.run(
                [
                    exiftool_bin,
                    "-overwrite_original",
                    "-tagsFromFile",
                    str(heic),
                    "-all:all",
                    "--Orientation",
                    str(jpg_out),
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    try:
        from PIL import Image, ImageOps

        for jpg_p in list(project_dir.glob("*.jpg")) + list(project_dir.glob("*.JPG")):
            if jpg_p.is_symlink():
                continue
            with Image.open(jpg_p) as im:
                ori = im.getexif().get(274, 1)
                if ori != 1:
                    st = jpg_p.stat()
                    upright = ImageOps.exif_transpose(im)
                    exif_bytes = upright.info.get("exif")
                    save_kw: dict[str, Any] = {"quality": 95, "subsampling": 0}
                    if exif_bytes:
                        save_kw["exif"] = exif_bytes
                    upright.save(jpg_p, "JPEG", **save_kw)
                    if exiftool_bin:
                        subprocess.run(
                            [exiftool_bin, "-overwrite_original", "-Orientation=1", "-n", str(jpg_p)],
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    os.utime(jpg_p, (st.st_atime, st.st_mtime))
                    print(f"[✓] Baked upright pixel orientation on {jpg_p.name} (was EXIF Orientation={ori})")
    except Exception as exc:
        print(f"Note: EXIF orientation check warning: {exc}")

    if exiftool_bin:
        for heic in list(project_dir.glob("*.HEIC")) + list(project_dir.glob("*.heic")):
            jpg_out = heic.with_suffix(".jpg")
            if jpg_out.exists() and abs(jpg_out.stat().st_mtime - heic.stat().st_mtime) > 2.0:
                subprocess.run(
                    [
                        exiftool_bin,
                        "-overwrite_original",
                        "-FileCreateDate<DateTimeOriginal",
                        "-FileModifyDate<DateTimeOriginal",
                        str(jpg_out),
                    ],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )


def _infer_gpx_timezone_name(project_dir: Path) -> Optional[str]:
    try:
        gpx_p, _ = select_primary_ride_gpx(project_dir, project_name=project_dir.name)
        if not gpx_p:
            return None
        pts, *_ = parse_gpx_with_summary(gpx_p)
        if not pts:
            return None
        lat0, lon0 = pts[0]["lat"], pts[0]["lon"]
        if 35.0 <= lat0 <= 45.0 and -10.0 <= lon0 <= 15.0:
            return "Europe/Madrid"
        if 32.0 <= lat0 <= 42.0 and -125.0 <= lon0 <= -114.0:
            return "America/Los_Angeles"
    except Exception:
        pass
    return None


def ensure_ride_gpx_if_missing(
    project_dir: Path,
    *,
    skip_autofetch: bool = False,
    allow_in_tests: bool = False,
) -> Optional[Path]:
    """
    Ensures a `.gpx` telemetry track exists in `project_dir` before `ranger-sync` and speech transcription run.
    If no `.gpx` file was manually exported, attempts a non-blocking 1Hz stream pull from Strava API for the project's date.
    """
    primary_gpx, _ = select_primary_ride_gpx(project_dir, project_name=project_dir.name)
    if primary_gpx is not None:
        return primary_gpx
    if skip_autofetch or os.environ.get("AGVS_OFFLINE") == "1":
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") and not allow_in_tests:
        return None
    if not re.match(r"^(20\d{2}-\d{2}-\d{2})(?:[_ -]|$)", project_dir.name):
        return None
    try:
        from agvs_core.strava_intel import fetch_and_write_strava_gpx

        fetched = fetch_and_write_strava_gpx(project_dir)
        if fetched is not None and fetched.exists():
            print(f"[✓] Auto-fetched Strava 1Hz GPX telemetry -> {fetched.name}")
            return fetched
    except Exception as exc:
        print(f"Note: Strava GPX auto-fetch skipped ({exc})")
    return None


def run_bleequp_ranger_sync_if_needed(project_dir: Path, skip_sync: bool, force_resync: bool = False) -> None:
    """Runs `ranger-sync apply --auto-shift --rename-shifted --write-filesystem` when BleeqUP media is present."""
    if skip_sync:
        print("Skipping ranger-sync (--skip-bleequp-sync flag set; files already fixed).")
        return
    marker = project_dir / ".bleequp_synced"
    if marker.exists() and not force_resync:
        print("Detected .bleequp_synced marker; BleeqUP media already processed.")
        return
    if not has_bleequp_files(project_dir):
        return
    sync_bin = find_binary("ranger-sync", required=False) or find_binary("bleequp-ranger-sync", required=False)
    if sync_bin:
        tz_name = _infer_gpx_timezone_name(project_dir)
        cmd = [
            sync_bin,
            "apply",
            str(project_dir),
            "--auto-shift",
            "--boundary-tolerance",
            "600",
            "--rename-shifted",
            "--write-filesystem",
            "--overwrite-original",
        ]
        if tz_name:
            cmd.extend(["--timezone", tz_name])
        print(f"Step 0b: Running {' '.join(cmd)}...")
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.stdout:
            print(res.stdout, end="")
        if (
            res.returncode == 2
            and "0 physical overlap conflicts among BleeqUP captures" in (res.stdout or "")
            and (
                "non-monotonic QuickTime atom vs timestamp inversion" in (res.stderr or "")
                or "QuickTime internal creation atom" in (res.stderr or "")
            )
            and "Non-physical BleeqUP timestamp overlap" not in (res.stderr or "")
        ):
            print(
                "Note: BleeqUP iOS reverse-gallery offload QuickTime atom order detected "
                "(0 physical capture overlaps); retrying ranger-sync with --allow-overlaps..."
            )
            res = subprocess.run(cmd + ["--allow-overlaps"], capture_output=True, text=True, check=False)
            if res.stdout:
                print(res.stdout, end="")
        if res.returncode == 0:
            marker.touch()
        else:
            if res.stderr:
                print(res.stderr, file=sys.stderr, end="")
            raise RuntimeError(
                f"ranger-sync failed with exit code {res.returncode} — aborting ingest to prevent out-of-order timeline."
            )
    else:
        print("Note: ranger-sync not on PATH; proceeding with existing files.")


def _extract_single_scaled_frame(
    ffmpeg_bin: str,
    video_path: Path,
    seek_s: float,
    out_jpg: Path,
    width_px: int,
) -> bool:
    """
    Extracts one scaled JPEG frame using Apple VideoToolbox hardware decode + `-threads 1` + background Utility QoS
    (~18 MB peak memory footprint vs 3.2 GB for 6-input software HEVC filter_complex), falling back to software `-threads 1`.
    """
    hw_args_options: tuple[tuple[str, ...], ...] = (
        ("-hwaccel", "videotoolbox", "-threads", "1"),
        ("-threads", "1"),
    ) if sys.platform == "darwin" else (("-threads", "1"),)

    for hw_args in hw_args_options:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            *hw_args,
            *(["-ss", f"{seek_s:.3f}"] if seek_s > 0.005 else []),
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={int(width_px)}:-1",
            "-q:v",
            "4",
            str(out_jpg),
        ]
        subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            preexec_fn=apply_background_media_qos if os.name == "posix" else None,
        )
        if out_jpg.exists() and out_jpg.stat().st_size > 256:
            return True
    return False


def generate_video_proxy_thumb(video_path: Path, proxy_dir: Path, duration_s: float) -> Optional[str]:
    """Extracts a 640px t=0.1s head frame (`*_head.jpg`), a 25% thumbnail (`*_thumb.jpg`), and a 3x2 strip (`*_strip.jpg`)."""
    import tempfile

    proxy_dir.mkdir(parents=True, exist_ok=True)
    head_path = proxy_dir / f"{video_path.stem}_head.jpg"
    thumb_path = proxy_dir / f"{video_path.stem}_thumb.jpg"
    strip_path = proxy_dir / f"{video_path.stem}_strip.jpg"
    ffmpeg_bin = find_binary("ffmpeg", required=False)

    if not head_path.exists() and ffmpeg_bin:
        _extract_single_scaled_frame(ffmpeg_bin, video_path, 0.100, head_path, 640)

    if not thumb_path.exists():
        if ffmpeg_bin:
            seek_s = max(0.0, round(duration_s * 0.25, 2))
            _extract_single_scaled_frame(ffmpeg_bin, video_path, seek_s, thumb_path, 640)
        else:
            subprocess.run(
                ["qlmanage", "-t", "-s", "640", "-o", str(proxy_dir), str(video_path)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                preexec_fn=apply_background_media_qos if os.name == "posix" else None,
            )
            ql_png = proxy_dir / f"{video_path.name}.png"
            if ql_png.exists():
                subprocess.run(
                    ["sips", "-s", "format", "jpeg", str(ql_png), "--out", str(thumb_path)],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    preexec_fn=apply_background_media_qos if os.name == "posix" else None,
                )
                ql_png.unlink(missing_ok=True)

    if duration_s >= 10.0 and not strip_path.exists() and ffmpeg_bin:
        # Sequential single-frame VideoToolbox decode + in-memory Pillow 3x2 stitch:
        # cuts peak RAM per worker from 3,200 MB down to ~18 MB (180x reduction) and wall time by ~6.8x.
        from PIL import Image

        times = [round(max(0.1, duration_s * frac), 2) for frac in (0.04, 0.21, 0.38, 0.56, 0.74, 0.91)]
        tiles: list[Image.Image] = []
        with tempfile.TemporaryDirectory(prefix="agvs_strip_") as td:
            td_p = Path(td)
            for idx, t_s in enumerate(times):
                tile_jpg = td_p / f"t{idx}.jpg"
                if _extract_single_scaled_frame(ffmpeg_bin, video_path, t_s, tile_jpg, 480):
                    with Image.open(tile_jpg) as im:
                        tiles.append(im.convert("RGB").copy())
        if len(tiles) == 6:
            tw, th = tiles[0].size
            sheet = Image.new("RGB", (tw * 3, th * 2))
            for idx, tile_im in enumerate(tiles):
                if tile_im.size != (tw, th):
                    tile_im = tile_im.resize((tw, th))
                sheet.paste(tile_im, ((idx % 3) * tw, (idx // 3) * th))
            tmp_strip = strip_path.with_suffix(".jpg.tmp")
            sheet.save(tmp_strip, format="JPEG", quality=84)
            tmp_strip.replace(strip_path)
    return f".proxies/{thumb_path.name}" if thumb_path.exists() else None


def probe_media_file(filepath: Path, proxy_dir: Path, *, extract_proxies: bool = True) -> dict[str, Any]:
    """Extracts resolution, aspect ratio, fps, duration, codec, QuickTime GPS, and creation timestamp."""
    ext = filepath.suffix.lower()
    info: dict[str, Any] = {
        "filename": filepath.name,
        "relpath": filepath.name,
        "media_type": "video" if ext in (".mp4", ".mov") else "still",
        "source_device": "unknown",
        "width": 0,
        "height": 0,
        "aspect_ratio": "16:9",
        "fps": 0.0,
        "duration_s": 0.0,
        "color_space": "Rec.709",
        "creation_time_utc": None,
        "qt_lat": None,
        "qt_lon": None,
        "proxy_thumb": None,
    }

    if info["media_type"] == "video":
        ffprobe_bin = find_binary("ffprobe", required=False)
        if ffprobe_bin:
            cmd = [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(filepath)]
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                preexec_fn=apply_background_media_qos if os.name == "posix" else None,
            )
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                fmt = data.get("format", {})
                tags = fmt.get("tags", {})
                info["duration_s"] = round(float(fmt.get("duration", 0.0)), 2)
                if fmt.get("bit_rate"):
                    info["video_bitrate_mbps"] = round(float(fmt["bit_rate"]) / 1e6, 2)

                for s in data.get("streams", []):
                    if s.get("codec_type") == "video":
                        info["width"] = int(s.get("width", 0))
                        info["height"] = int(s.get("height", 0))
                        r_fps = str(s.get("r_frame_rate", "30/1")).split("/")
                        info["fps"] = round(float(r_fps[0]) / max(float(r_fps[1]) if len(r_fps) > 1 else 1.0, 1.0), 2)
                        trc = str(s.get("color_transfer", ""))
                        if "arib-std-b67" in trc or "smpte2084" in trc:
                            info["color_space"] = "BT.2020_HDR"
                        break

                info["source_device"] = classify_video_source_device(filepath, info["width"], info["height"], tags)
                if info["source_device"] == "DJI_Osmo_Action_5_Pro":
                    for wav_ext in (".WAV", ".wav"):
                        wav_cand = filepath.with_suffix(wav_ext)
                        if wav_cand.exists():
                            info["companion_wav_backup"] = wav_cand.name
                            break
                elif info["source_device"] == "BleeqUP_Ranger_AI":
                    major_brand = str(tags.get("major_brand") or "").strip().lower()
                    br_mbps = float(info.get("video_bitrate_mbps") or 0.0)
                    if major_brand == "mp42" or br_mbps > 60.0:
                        info["rover_unstabilized_raw"] = True
                ctime = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")
                if ctime:
                    dt_utc = parse_media_utc(str(ctime))
                    info["creation_time_utc"] = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if dt_utc else str(ctime)
                loc_iso = tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location")
                if loc_iso:
                    info["qt_lat"], info["qt_lon"] = parse_iso6709(str(loc_iso))
        if extract_proxies:
            info["proxy_thumb"] = generate_video_proxy_thumb(filepath, proxy_dir, info["duration_s"])
        head_candidate = proxy_dir / f"{filepath.stem}_head.jpg"
        if head_candidate.exists():
            info["proxy_head_thumb"] = f".proxies/{head_candidate.name}"
    else:
        still_meta = probe_still_exif(filepath)
        info["width"] = still_meta["width"]
        info["height"] = still_meta["height"]
        info["creation_time_utc"] = still_meta["creation_time_utc"]
        if still_meta.get("camera_tz_offset"):
            info["camera_tz_offset"] = still_meta["camera_tz_offset"]
        if still_meta.get("qt_lat") is not None:
            info["qt_lat"] = still_meta["qt_lat"]
            info["qt_lon"] = still_meta["qt_lon"]
        if (info["width"], info["height"]) in ((4656, 3496), (3496, 4656)) or is_bleequp_filename(filepath.name):
            info["source_device"] = "BleeqUP_Ranger_AI"
        else:
            info["source_device"] = "Still_Camera_Or_Scan"

    if info["width"] and info["height"]:
        ratio = info["width"] / info["height"]
        if ratio < 0.85:
            info["aspect_ratio"] = "9:16_portrait"
        elif ratio < 1.55:
            info["aspect_ratio"] = "4:3_or_vintage"
        else:
            info["aspect_ratio"] = "16:9_wide"

    if not info["creation_time_utc"]:
        mtime = dt.datetime.fromtimestamp(filepath.stat().st_mtime, tz=dt.timezone.utc)
        info["creation_time_utc"] = mtime.strftime("%Y-%m-%dT%H:%M:%SZ")

    if is_calibration_clock_filename(filepath.name):
        info["calibration_clock_only"] = True
        info["exclude_from_timeline"] = True

    return info


def detect_genre(requested_genre: str, gpx_points: list[dict[str, Any]], media_items: list[dict[str, Any]]) -> str:
    if requested_genre != "auto":
        return requested_genre
    videos = [m for m in media_items if m["media_type"] == "video"]
    if not videos and media_items:
        return "archival_slideshow"
    if gpx_points:
        avg_spd = sum(p["speed_kmh"] for p in gpx_points) / max(len(gpx_points), 1)
        return "cycling_ride" if avg_spd >= 10.0 else "hike_outdoor"
    if any(m["source_device"] == "BleeqUP_Ranger_AI" for m in media_items):
        return "cycling_ride"
    return "social_event"


def compute_editorial_guidance(item_info: dict[str, Any], genre: str, gpx_points: list[dict[str, Any]]) -> dict[str, Any]:
    """Computes phase, duration recommendations, and Imperial/metric telemetry."""
    if genre == "archival_slideshow":
        return {
            "phase": "Archival_Memory_Slide",
            "highlight_score": 80,
            "recommended_hold_s": 4.5,
            "framing_mode": "Full_Bleed_Ken_Burns",
            "recommended_audio_gain_db": -99.0,
            "music_baseline_db": -16.0,
        }

    if genre == "social_event" or not gpx_points:
        is_vid = item_info["media_type"] == "video"
        return {
            "phase": "Story_Scene_Or_Dialogue" if is_vid else "Story_Photo_Highlight",
            "highlight_score": 75,
            "recommended_in_s": 0.0,
            "recommended_out_s": min(item_info["duration_s"], 5.0) if is_vid else 3.5,
            "recommended_audio_gain_db": 0.0 if is_vid else -99.0,
            "music_baseline_db": -17.5 if is_vid else -16.0,
            "music_speech_duck_db": -24.0,
        }

    media_dt = parse_media_utc(item_info, gpx_points) or gpx_points[0]["time"]
    in_gpx_ride_window = bool(
        gpx_points[0]["time"] - dt.timedelta(seconds=120)
        <= media_dt
        <= gpx_points[-1]["time"] + dt.timedelta(seconds=120)
    )
    nearest = min(gpx_points, key=lambda p: abs((p["time"] - media_dt).total_seconds()))
    if abs((nearest["time"] - media_dt).total_seconds()) > 1800 and item_info.get("qt_lat") and item_info.get("qt_lon"):
        nearest = min(
            gpx_points,
            key=lambda p: haversine_m(item_info["qt_lat"], item_info["qt_lon"], p["lat"], p["lon"]),
        )
    gpx_spatial_error_m = None
    if in_gpx_ride_window and item_info.get("qt_lat") is not None and item_info.get("qt_lon") is not None:
        gpx_spatial_error_m = round(
            haversine_m(item_info["qt_lat"], item_info["qt_lon"], nearest["lat"], nearest["lon"]), 1
        )

    dur_s = float(item_info.get("duration_s") or 0.0)
    clip_window = [p for p in gpx_points if -1.0 <= (p["time"] - media_dt).total_seconds() <= max(dur_s, 1.0)] or [nearest]

    def _pt_mph(pt: dict[str, Any]) -> float:
        if pt.get("spd_mph_exact") is not None:
            return float(pt["spd_mph_exact"])
        if pt.get("spd_mph") is not None:
            return float(pt["spd_mph"])
        return float(pt.get("speed_kmh") or 0.0) * 0.621371

    spd = round(sum(p["speed_kmh"] for p in clip_window) / len(clip_window), 1)
    spd_mph = round(sum(_pt_mph(p) for p in clip_window) / len(clip_window), 1)
    best_spd_pt = max(clip_window, key=_pt_mph)
    max_spd_mph = round(_pt_mph(best_spd_pt), 1)
    max_spd_mph_exact = round(_pt_mph(best_spd_pt), 2)
    max_spd_offset_s = round(max(0.0, (best_spd_pt["time"] - media_dt).total_seconds()), 1)
    grad = round(sum(p["gradient_pct"] for p in clip_window) / len(clip_window), 1)
    max_grad_pct = round(max(clip_window, key=lambda p: abs(p["gradient_pct"]))["gradient_pct"], 1)
    hrs = [p["hr"] for p in clip_window if p.get("hr")]
    hr = int(round(sum(hrs) / len(hrs))) if hrs else (nearest["hr"] or 120)
    max_hr = max(hrs) if hrs else hr
    pwr_pts = [p for p in clip_window if p.get("power") is not None]
    pwrs = [p["power"] for p in pwr_pts]
    pwr = int(round(sum(pwrs) / len(pwrs))) if pwrs else (nearest["power"] or 0)
    max_pwr_offset_s = 0.0
    if len(pwr_pts) >= 3:
        best_i = max(range(len(pwr_pts) - 2), key=lambda i: sum(pwrs[i : i + 3]))
        max_pwr = int(round(sum(pwrs[best_i : best_i + 3]) / 3.0))
        max_pwr_offset_s = round(max(0.0, (pwr_pts[best_i + 1]["time"] - media_dt).total_seconds()), 1)
    elif pwr_pts:
        best_p = max(pwr_pts, key=lambda p: p["power"])
        max_pwr = int(best_p["power"])
        max_pwr_offset_s = round(max(0.0, (best_p["time"] - media_dt).total_seconds()), 1)
    else:
        max_pwr = 0
    dist_mi = round(nearest["dist_km"] * 0.621371, 2)
    ele_ft = round(nearest["ele"] * 3.28084, 0)

    if genre == "hike_outdoor":
        phase = "Summit_Or_Trail_Break" if spd < 0.8 else ("Steep_Trail_Ascent" if grad >= 8.0 else "Scenic_Trail_Walk")
        gain_db = -6.0
        music_folder_hint = "02_Scenic_Wonder"
    else:
        if spd < 2.5:
            phase = "Cafe_Or_Vista_Stop"
            music_folder_hint = "04_Warm_Social_And_Retro"
        elif grad >= 5.0:
            phase = "Climb_Effort"
            music_folder_hint = "03_Punchy_Climbs"
        elif spd >= 40.0 and grad <= -2.5:
            phase = "High_Speed_Descent"
            music_folder_hint = "03_Punchy_Climbs"
        else:
            phase = "Peloton_Paceline_Cruising"
            music_folder_hint = "01_Rolling_Cadence"
        gain_db = -24.0 if (item_info["source_device"] == "BleeqUP_Ranger_AI" and spd >= 40.0) else -6.0

    rec_in = 0.5 if item_info["source_device"] == "BleeqUP_Ranger_AI" and item_info["duration_s"] > 3.0 else 0.0
    rec_out = max(rec_in + 2.5, min(item_info["duration_s"] - 0.5, rec_in + 4.0))
    score = min(100, int(40 + abs(grad) * 4 + (spd * 0.6) + ((hr - 100) * 0.2) + (pwr * 0.05)))
    is_interesting_telemetry = bool(
        item_info["media_type"] == "video"
        and (max_spd_mph >= 25.0 or abs(max_grad_pct) >= 4.0 or max_pwr >= 150 or max_hr >= 135)
    )

    return {
        "phase": phase,
        "music_folder_hint": music_folder_hint,
        "matched_gpx_utc": nearest["time"].isoformat(),
        "in_gpx_ride_window": in_gpx_ride_window,
        "gpx_spatial_error_m": gpx_spatial_error_m,
        "distance_mi": dist_mi,
        "elevation_ft": int(ele_ft),
        "speed_mph": spd_mph,
        "max_speed_mph": max_spd_mph,
        "max_speed_mph_exact": max_spd_mph_exact,
        "max_speed_offset_s": max_spd_offset_s,
        "distance_km": nearest["dist_km"],
        "elevation_m": nearest["ele"],
        "speed_kmh": spd,
        "gradient_pct": grad,
        "max_gradient_pct": max_grad_pct,
        "hr_bpm": nearest["hr"],
        "max_hr_bpm": max_hr,
        "power_w": nearest["power"],
        "max_power_w": max_pwr,
        "max_power_offset_s": max_pwr_offset_s,
        "lat": nearest["lat"],
        "lon": nearest["lon"],
        "show_telemetry_widget": is_interesting_telemetry,
        "highlight_score": score,
        "recommended_in_s": round(rec_in, 2),
        "recommended_out_s": round(rec_out, 2),
        "recommended_audio_gain_db": gain_db,
        "music_baseline_db": -17.5,
    }


def verify_and_refine_bleequp_stop_sync(
    project_dir: Path,
    gpx_points: list[dict[str, Any]],
    media_items: list[dict[str, Any]],
    proxy_dir: Path,
) -> bool:
    """Uses Gemini Vision on contact strips around GPX stationary stops to catch subtle 10-300s RTC drift."""
    if not gpx_points or len(gpx_points) < 20 or not os.environ.get("GEMINI_API_KEY"):
        return False
    sync_bin = find_binary("ranger-sync", required=False) or find_binary("bleequp-ranger-sync", required=False)
    if not sync_bin:
        return False

    stops = []
    for i in range(len(gpx_points) - 1):
        pa, pb = gpx_points[i], gpx_points[i + 1]
        gap_s = (pb["time"] - pa["time"]).total_seconds()
        if gap_s >= 180.0 and haversine_m(pa["lat"], pa["lon"], pb["lat"], pb["lon"]) <= 150.0:
            stops.append((pa["time"].timestamp(), pb["time"].timestamp()))
    if not stops:
        return False

    stop_start, stop_end = stops[0]
    candidates = []
    for m in media_items:
        if m.get("source_device") != "BleeqUP_Ranger_AI" or m.get("media_type") != "video":
            continue
        ts_dt = parse_media_utc(m, gpx_points)
        if not ts_dt:
            continue
        ts = ts_dt.timestamp()
        if stop_start - 180.0 <= ts <= stop_start + 60.0 and m.get("duration_s", 0) >= 15.0:
            candidates.append((ts, m))
    if not candidates:
        return False

    candidates.sort(key=lambda x: abs((x[0] + x[1]["duration_s"] * 0.4) - stop_start))
    cand_ts, cand_m = candidates[0]
    strip_file = proxy_dir / f"{Path(cand_m['filename']).stem}_strip.jpg"
    if not strip_file.exists():
        return False

    try:
        from google import genai
        from PIL import Image
        from agvs_core.ai_creative import _generate_vision_content

        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        dur = cand_m["duration_s"]
        prompt = (
            f"This 3x2 contact sheet shows 6 evenly spaced frames across a {dur:.1f}-second cycling POV video. "
            f"Does this clip show the cyclist riding and then arriving/stopping at a cafe or building entrance? "
            f'Return ONLY valid JSON: {{"arrives_at_stop": true/false, "stop_second": number}}'
        )
        resp = _generate_vision_content(client, [Image.open(strip_file), prompt], json_mode=True)
        data = json.loads((resp.text or "{}").strip())
        if data.get("arrives_at_stop") and isinstance(data.get("stop_second"), (int, float)):
            residual_s = round(stop_start - (cand_ts + float(data["stop_second"])))
            if 10 <= abs(residual_s) <= 300:
                pre_files = []
                for m in media_items:
                    if not is_bleequp_filename(m["filename"]):
                        continue
                    t_dt = parse_media_utc(m, gpx_points)
                    if t_dt and t_dt.timestamp() <= stop_end - 300.0:
                        pre_files.append(m["filename"])
                if pre_files:
                    spec = f"{','.join(pre_files)}:{residual_s:+d}s"
                    subprocess.run(
                        [
                            sync_bin,
                            "apply",
                            str(project_dir),
                            "--shift-files",
                            spec,
                            "--rename-shifted",
                            "--write-filesystem",
                            "--overwrite-original",
                        ],
                        check=False,
                    )
                    return True
    except Exception as exc:
        print(f"Note: AI stop-sync check skipped ({exc})")
    return False


def parse_gpx_anchor_spec(spec: str) -> dict[str, Any]:
    """Parses `CLIP[@SEC]=LAT,LON[:LABEL]` into a structured visual GPX ground-truth anchor."""
    raw = (spec or "").strip()
    if "=" not in raw:
        raise ValueError(f"Invalid --gpx-anchor '{spec}'; expected CLIP[@SEC]=LAT,LON[:LABEL]")
    lhs, rhs = raw.split("=", 1)
    if "@" in lhs:
        clip_ref, sec_str = lhs.rsplit("@", 1)
        clip_offset_s = float(sec_str)
    else:
        clip_ref = lhs
        clip_offset_s = 0.0

    label = ""
    coord_part = rhs
    if ":" in rhs:
        coord_part, label = rhs.split(":", 1)
    parts = [p.strip() for p in coord_part.split(",")]
    if len(parts) != 2:
        raise ValueError(f"Invalid coordinates in --gpx-anchor '{spec}'; expected LAT,LON")
    return {
        "clip": Path(clip_ref.strip()).name,
        "clip_offset_s": round(clip_offset_s, 2),
        "lat": float(parts[0]),
        "lon": float(parts[1]),
        "label": label.strip(),
    }


def verify_visual_gpx_anchors(
    media_items: list[dict[str, Any]],
    gpx_points: list[dict[str, Any]],
    anchors: list[dict[str, Any]],
    forward_los_max_s: float = 8.0,
) -> list[dict[str, Any]]:
    """Cross-checks visual landmark frames (`clip@sec`) against GPX coordinates right at ingest time.

    Records ground-truth `anchor_in_s` on the media item so downstream `/storyboard` and `/build-timeline`
    never cut past `t=0.0s` when a landmark sign/bridge/building appears at clip start, and measures any
    residual camera clock drift before it can propagate past Stage 0.
    """
    if not anchors or not gpx_points:
        return []

    by_key: dict[str, dict[str, Any]] = {}
    for m in media_items:
        fn = str(m.get("filename", ""))
        by_key[fn.lower()] = m
        by_key[Path(fn).stem.lower()] = m

    verified: list[dict[str, Any]] = []
    for anc in anchors:
        clip_ref = str(anc.get("clip", "")).strip()
        item = by_key.get(clip_ref.lower()) or by_key.get(Path(clip_ref).stem.lower())
        if not item:
            print(f"Warning: Visual GPX anchor clip '{clip_ref}' not found in media folder.")
            continue
        clip_dt = parse_media_utc(item, gpx_points)
        if not clip_dt:
            continue
        offset_s = float(anc.get("clip_offset_s", 0.0))
        frame_dt = clip_dt + dt.timedelta(seconds=offset_s)
        pin_lat = float(anc["lat"])
        pin_lon = float(anc["lon"])

        dists = [(haversine_m(pin_lat, pin_lon, p["lat"], p["lon"]), p) for p in gpx_points]
        min_d = min(d for d, _ in dists)
        corridor = [p for d, p in dists if d <= min_d + 25.0]
        best_pt = min(corridor, key=lambda p: abs((p["time"] - frame_dt).total_seconds()))
        best_dist_m = round(haversine_m(pin_lat, pin_lon, best_pt["lat"], best_pt["lon"]), 1)

        raw_delta_s = round((best_pt["time"] - frame_dt).total_seconds(), 2)
        if 0.0 <= raw_delta_s <= forward_los_max_s:
            residual_drift_s = 0.0
        elif raw_delta_s > forward_los_max_s:
            residual_drift_s = round(raw_delta_s - forward_los_max_s, 2)
        else:
            residual_drift_s = raw_delta_s

        record = {
            "clip": item["filename"],
            "clip_offset_s": round(offset_s, 2),
            "lat": pin_lat,
            "lon": pin_lon,
            "label": anc.get("label", ""),
            "frame_utc": frame_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "matched_gpx_utc": best_pt["time"].isoformat(),
            "distance_from_pin_m": best_dist_m,
            "gpx_distance_mi": round(best_pt["dist_km"] * 0.621371, 2),
            "gpx_distance_km": best_pt["dist_km"],
            "raw_pass_delta_s": raw_delta_s,
            "residual_clock_drift_s": residual_drift_s,
            "status": "verified_locked" if abs(residual_drift_s) <= 5.0 else "clock_drift_detected",
        }
        item["visual_gpx_anchor"] = record
        if isinstance(item.get("editorial"), dict):
            item["editorial"]["recommended_in_s"] = round(offset_s, 2)
            item["editorial"]["visual_anchor_locked"] = True
        if abs(residual_drift_s) > 5.0:
            print(
                f"WARNING [GPX Landmark Anchor]: {item['filename']}@{offset_s:.1f}s ({anc.get('label', 'pin')}) "
                f"shows {residual_drift_s:+.1f}s clock drift vs GPX ({best_dist_m}m from pin)!"
            )
        else:
            print(
                f"Locked GPX Landmark Anchor: {item['filename']}@{offset_s:.1f}s -> "
                f"mi {record['gpx_distance_mi']} ({best_dist_m}m from pin, pass +{raw_delta_s:.1f}s, drift 0.0s)"
            )
        verified.append(record)
    return verified


def detect_multi_camera_overlaps(
    media_items: list[dict[str, Any]],
    gpx_points: Optional[list[dict[str, Any]]] = None,
    min_overlap_s: float = 0.5,
) -> list[dict[str, Any]]:
    """
    Detects simultaneous multi-camera video overlaps across distinct devices (e.g., DJI Osmo Action 5 Pro,
    BleeqUP Rover, iPhone 15 Pro) and computes exact sync offsets (`offset_b_minus_a_s`) per Article XIX.
    """
    pts = gpx_points or []
    spans: list[tuple[float, float, dict[str, Any]]] = []
    for item in media_items:
        if item.get("media_type") != "video" or item.get("exclude_from_timeline"):
            continue
        dur = float(item.get("duration_s") or 0.0)
        if dur <= 0.0:
            continue
        dt_start = parse_media_utc(item, pts)
        if dt_start is None:
            continue
        s_ep = dt_start.timestamp()
        spans.append((s_ep, s_ep + dur, item))

    spans.sort(key=lambda x: (x[0], x[2].get("filename", "")))
    overlaps: list[dict[str, Any]] = []
    for i in range(len(spans)):
        s1, e1, m1 = spans[i]
        dev1 = str(m1.get("source_device") or "unknown")
        for j in range(i + 1, len(spans)):
            s2, e2, m2 = spans[j]
            if s2 >= e1:
                break
            dev2 = str(m2.get("source_device") or "unknown")
            if dev1 == dev2:
                continue
            ov = min(e1, e2) - max(s1, s2)
            if ov >= min_overlap_s:
                ov_start = dt.datetime.fromtimestamp(max(s1, s2), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                ov_end = dt.datetime.fromtimestamp(min(e1, e2), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                overlaps.append(
                    {
                        "clip_a": m1["filename"],
                        "device_a": dev1,
                        "clip_b": m2["filename"],
                        "device_b": dev2,
                        "overlap_s": round(ov, 2),
                        "offset_b_minus_a_s": round(s2 - s1, 2),
                        "overlap_start_utc": ov_start,
                        "overlap_end_utc": ov_end,
                    }
                )
    return overlaps


def mine_continuous_roll_subclip_anchors(
    media_items: list[dict[str, Any]] | dict[str, Any],
    multi_camera_overlaps: Optional[list[dict[str, Any]]] = None,
    transcripts_by_file: Optional[dict[str, list[dict[str, Any]]]] = None,
    min_clip_dur_s: float = 12.0,
) -> dict[str, list[dict[str, Any]]]:
    """
    Mine high-signal subclip anchors across continuous (`>= 12s` and `5–20+ min`) camera rolls
    rather than defaulting blindly to clip starts (`src_in = 0.0`):
      (a) `whisper-cli` live speech / spoken "voice-bookmark" windows (`0.25s` pre-roll, `0.65s` tail hold)
      (b) `editorial.max_power_w` / `editorial.max_speed_mph` athletic peak windows
      (c) `>= 3.0s` lateral BleeqUP Rover head-turn / landmark windows
      (d) Synchronized `multi_camera_overlaps` 180-degree reverse-angle reaction handoffs
          (`src_in_B = src_out_A - offset_b_minus_a_s`, strictly monotonic physical time, zero time-rewinds).
    """
    if isinstance(media_items, dict):
        overlaps = multi_camera_overlaps if multi_camera_overlaps is not None else (media_items.get("multi_camera_overlaps") or [])
        items_seq: list[dict[str, Any]] = list(media_items.get("media_inventory") or media_items.get("clips") or [])
    else:
        overlaps = multi_camera_overlaps or []
        items_seq = media_items
    tx_map = {k.lower(): v for k, v in (transcripts_by_file or {}).items()}
    items_by_name = {str(m.get("filename") or ""): m for m in items_seq if m.get("filename")}
    mined_by_file: dict[str, list[dict[str, Any]]] = {}

    for item in items_seq:
        if item.get("media_type") != "video" or item.get("exclude_from_timeline"):
            continue
        fname = str(item.get("filename") or "")
        dur_s = float(item.get("duration_s") or 0.0)
        if not fname or dur_s < min_clip_dur_s:
            continue

        anchors: list[dict[str, Any]] = []

        # (a) whisper-cli live speech / spoken "voice-bookmark" windows
        raw_segs = (
            tx_map.get(fname.lower())
            or item.get("transcript_segments")
            or item.get("offline_dialogue_segments")
            or []
        )
        for seg in raw_segs:
            if not isinstance(seg, dict):
                continue
            st_raw = seg.get("start_s", seg.get("start"))
            ed_raw = seg.get("end_s", seg.get("end"))
            if st_raw is None and isinstance(seg.get("offsets"), dict):
                st_raw = float(seg["offsets"].get("from", 0.0)) / 1000.0
                ed_raw = float(seg["offsets"].get("to", 0.0)) / 1000.0
            if st_raw is None:
                continue
            st_f = max(0.0, float(st_raw))
            ed_f = min(dur_s, max(st_f + 0.5, float(ed_raw) if ed_raw is not None else st_f + 2.5))
            txt = str(seg.get("text") or "").strip()
            if not txt:
                continue
            in_s = round(max(0.0, st_f - 0.25), 2)
            out_s = round(min(dur_s, ed_f + 0.65), 2)
            if out_s - in_s >= 1.2:
                anchors.append({
                    "kind": "whisper_speech_bookmark",
                    "src_in_s": in_s,
                    "src_out_s": out_s,
                    "dur_s": round(out_s - in_s, 2),
                    "priority": 100,
                    "label": txt[:120],
                })

        # (b) editorial.max_power_w / max_speed_mph peaks
        ed = item.get("editorial") or {}
        if isinstance(ed, dict):
            max_pwr = int(ed.get("max_power_w") or 0)
            pwr_off = float(ed.get("max_power_offset_s") or 0.0)
            if max_pwr >= 150 and 0.0 <= pwr_off <= dur_s:
                in_s = round(max(0.0, min(dur_s - 3.5, pwr_off - 2.0)), 2)
                out_s = round(min(dur_s, in_s + 5.5), 2)
                anchors.append({
                    "kind": "max_power_peak",
                    "src_in_s": in_s,
                    "src_out_s": out_s,
                    "dur_s": round(out_s - in_s, 2),
                    "priority": 90,
                    "metric_value": max_pwr,
                    "label": f"Peak effort {max_pwr}W @ {pwr_off:.1f}s",
                })
            max_spd = float(ed.get("max_speed_mph") or 0.0)
            spd_off = float(ed.get("max_speed_offset_s") or 0.0)
            if max_spd >= 20.0 and 0.0 <= spd_off <= dur_s:
                in_s = round(max(0.0, min(dur_s - 3.0, spd_off - 1.5)), 2)
                out_s = round(min(dur_s, in_s + 4.5), 2)
                anchors.append({
                    "kind": "max_speed_peak",
                    "src_in_s": in_s,
                    "src_out_s": out_s,
                    "dur_s": round(out_s - in_s, 2),
                    "priority": 82,
                    "metric_value": max_spd,
                    "label": f"Peak speed {max_spd:.1f} mph @ {spd_off:.1f}s",
                })

        # (c) >= 3.0s lateral Rover head-turns & landmark pans
        if item.get("source_device") == "BleeqUP_Ranger_AI":
            for sc in (item.get("subclips") or []):
                if not isinstance(sc, dict):
                    continue
                seg = sc.get("segment")
                if isinstance(seg, (list, tuple)) and len(seg) == 2:
                    s0, s1 = float(seg[0]), float(seg[1])
                else:
                    s0 = float(sc.get("start_s", 0.0) or 0.0)
                    s1 = float(sc.get("end_s") if sc.get("end_s") is not None else (s0 + float(sc.get("dur_s", 0.0) or 0.0)))
                span = s1 - s0
                desc = str(sc.get("description") or sc.get("label") or "").strip()
                desc_low = desc.lower()
                is_head_turn = bool(sc.get("head_turn")) or any(
                    kw in desc_low
                    for kw in ("head-turn", "head turn", "glance", "lateral", "pan", "look", "reveal", "overlook", "sign")
                )
                if span >= 3.0 and is_head_turn:
                    in_s = round(max(0.0, s0), 2)
                    out_s = round(min(dur_s, s1), 2)
                    if out_s - in_s >= 3.0:
                        anchors.append({
                            "kind": "rover_lateral_head_turn",
                            "src_in_s": in_s,
                            "src_out_s": out_s,
                            "dur_s": round(out_s - in_s, 2),
                            "priority": 88,
                            "label": desc or f"Rover lateral head-turn ({out_s - in_s:.1f}s)",
                        })

        if anchors:
            anchors.sort(key=lambda a: (-int(a.get("priority", 0)), float(a["src_in_s"])))
            mined_by_file[fname] = anchors

    # (d) Synchronized multi_camera_overlaps pairing forward POV with reverse-angle / companion reactions
    #     Enforces strictly monotonic time: src_in_B = src_out_A - offset_b_minus_a_s (zero time-rewinds!)
    for ov in overlaps:
        fn_a = str(ov.get("clip_a") or "")
        fn_b = str(ov.get("clip_b") or "")
        m_a = items_by_name.get(fn_a)
        m_b = items_by_name.get(fn_b)
        if not m_a or not m_b:
            continue
        dur_a = float(m_a.get("duration_s") or 0.0)
        dur_b = float(m_b.get("duration_s") or 0.0)
        offset_ba = float(ov.get("offset_b_minus_a_s") or 0.0)
        # Overlap interval expressed in Clip A's local time [ov_a_start, ov_a_end]
        ov_a_start = max(0.0, offset_ba)
        ov_a_end = min(dur_a, offset_ba + dur_b)
        if ov_a_end - ov_a_start < 4.5:
            continue

        # Prefer an existing high-signal anchor on Clip A inside the overlap window; otherwise pick mid-overlap
        cand_a_in = round(ov_a_start + min(3.0, max(0.0, (ov_a_end - ov_a_start - 7.0) * 0.35)), 2)
        for ex in mined_by_file.get(fn_a, []):
            if ov_a_start <= float(ex["src_in_s"]) and (float(ex["src_in_s"]) + 2.5) <= (ov_a_end - 2.0):
                cand_a_in = float(ex["src_in_s"])
                break
        cut_a_dur = min(3.5, round((ov_a_end - cand_a_in) * 0.5, 2))
        src_in_a = round(cand_a_in, 2)
        src_out_a = round(src_in_a + max(2.0, cut_a_dur), 2)
        # Frame-locked monotonic handoff formula: src_in_B = src_out_A - offset_b_minus_a_s
        src_in_b = round(src_out_a - offset_ba, 2)
        if src_in_b < 0.0 or src_in_b + 1.8 > dur_b:
            continue
        src_out_b = round(min(dur_b, src_in_b + 3.5), 2)

        handoff = {
            "lead_clip": fn_a,
            "lead_device": m_a.get("source_device"),
            "src_in_a": src_in_a,
            "src_out_a": src_out_a,
            "reaction_clip": fn_b,
            "reaction_device": m_b.get("source_device"),
            "src_in_b": src_in_b,
            "src_out_b": src_out_b,
            "offset_b_minus_a_s": round(offset_ba, 2),
            "time_rewind_s": 0.0,
        }
        ov["reverse_angle_handoff"] = handoff
        mined_by_file.setdefault(fn_b, []).append({
            "kind": "reverse_angle_intercut",
            "paired_with": fn_a,
            "src_in_s": src_in_b,
            "src_out_s": src_out_b,
            "dur_s": round(src_out_b - src_in_b, 2),
            "priority": 94,
            "label": f"Monotonic reverse-angle handoff after {fn_a}@{src_out_a:.2f}s (0.0s rewind)",
        })

    for fname, anchors in mined_by_file.items():
        anchors.sort(key=lambda a: (-int(a.get("priority", 0)), float(a["src_in_s"])))
        item = items_by_name[fname]
        item["continuous_roll_anchors"] = anchors
        ed = item.get("editorial")
        if (
            isinstance(ed, dict)
            and not ed.get("visual_anchor_locked")
            and float(item.get("duration_s") or 0.0) >= 30.0
        ):
            non_zero = [a for a in anchors if float(a["src_in_s"]) >= 1.5]
            top = non_zero[0] if non_zero else anchors[0]
            ed["recommended_in_s"] = round(float(top["src_in_s"]), 2)
            ed["recommended_out_s"] = round(float(top["src_out_s"]), 2)

    return mined_by_file


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute forward compass bearing in degrees `[0, 360)` between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def detect_scenic_music_swell_opportunities(
    media_items: list[dict[str, Any]],
    gpx_points: list[dict[str, Any]],
    *,
    multi_camera_overlaps: Optional[list[dict[str, Any]]] = None,
    min_window_s: float = 45.0,
    max_window_s: float = 150.0,
    max_results: int = 3,
) -> list[dict[str, Any]]:
    """Auto-discover dynamic climbs & fast winding descents (`45s–150s`) ideal for optional VO-free pure-music swells.

    Scores continuous video clips (`duration_s >= min_window_s`) against GPX speed, grade, elevation change,
    compass-bearing curvature (sweeping bends / switchbacks where scenery changes rapidly), and dual-camera
    overlaps so `/storyboard` can proactively suggest pure-music scenery swells to the operator.
    """
    if not media_items or not gpx_points or len(gpx_points) < 10:
        return []

    overlap_by_clip: dict[str, list[str]] = {}
    for ov in multi_camera_overlaps or []:
        ca = str(ov.get("clip_a") or "")
        cb = str(ov.get("clip_b") or "")
        if ca and cb and float(ov.get("overlap_duration_s") or 0.0) >= 12.0:
            overlap_by_clip.setdefault(ca, []).append(cb)
            overlap_by_clip.setdefault(cb, []).append(ca)

    opportunities: list[dict[str, Any]] = []
    step_s = 15.0

    for item in media_items:
        if item.get("media_type") != "video" or item.get("exclude_from_timeline") or item.get("calibration_clock_only"):
            continue
        clip_dur = float(item.get("duration_s") or 0.0)
        if clip_dur < min_window_s:
            continue
        clip_dt = parse_media_utc(item, gpx_points)
        if clip_dt is None:
            continue
        fname = str(item.get("filename") or "")
        clip_pts = [
            p for p in gpx_points
            if 0.0 <= (p["time"] - clip_dt).total_seconds() <= clip_dur
        ]
        if len(clip_pts) < 8:
            continue

        target_win_s = min(max_window_s, max(min_window_s, min(90.0, round(clip_dur * 0.75, 1))))
        best_for_clip: dict[str, Any] | None = None
        w_start = 0.0
        while w_start + min_window_s <= clip_dur + 0.5:
            w_end = min(clip_dur, w_start + target_win_s)
            if w_end - w_start < min_window_s - 0.5:
                break
            sub_pts = [
                p for p in clip_pts
                if w_start <= (p["time"] - clip_dt).total_seconds() <= w_end
            ]
            if len(sub_pts) >= 6:
                def _sub_pt_mph(pt: dict[str, Any]) -> float:
                    if pt.get("spd_mph_exact") is not None:
                        return float(pt["spd_mph_exact"])
                    if pt.get("spd_mph") is not None:
                        return float(pt["spd_mph"])
                    return float(pt.get("speed_kmh") or 0.0) * 0.621371

                avg_mph = sum(_sub_pt_mph(p) for p in sub_pts) / len(sub_pts)
                max_mph = max(_sub_pt_mph(p) for p in sub_pts)
                avg_grad = sum(float(p.get("gradient_pct") or 0.0) for p in sub_pts) / len(sub_pts)
                ele_delta_m = float(sub_pts[-1].get("ele") or 0.0) - float(sub_pts[0].get("ele") or 0.0)
                dist_km = max(0.05, float(sub_pts[-1].get("dist_km") or 0.0) - float(sub_pts[0].get("dist_km") or 0.0))

                # Measure heading curvature across >= 12m chord segments so GPS jitter at low speed never inflates turns
                bearings: list[float] = []
                anchor_pt = sub_pts[0]
                for pt in sub_pts[1:]:
                    if haversine_m(anchor_pt["lat"], anchor_pt["lon"], pt["lat"], pt["lon"]) >= 12.0:
                        bearings.append(_bearing_deg(anchor_pt["lat"], anchor_pt["lon"], pt["lat"], pt["lon"]))
                        anchor_pt = pt

                total_turn_deg = 0.0
                curve_count = 0
                accum_curve = 0.0
                for bi in range(1, len(bearings)):
                    d_ang = bearings[bi] - bearings[bi - 1]
                    if d_ang > 180.0:
                        d_ang -= 360.0
                    elif d_ang < -180.0:
                        d_ang += 360.0
                    total_turn_deg += abs(d_ang)
                    if accum_curve * d_ang < 0:
                        accum_curve = d_ang
                    else:
                        accum_curve += d_ang
                    if abs(accum_curve) >= 32.0:
                        curve_count += 1
                        accum_curve = 0.0

                curvature_per_km = total_turn_deg / dist_km
                companions = overlap_by_clip.get(fname) or []
                dual_cam_bonus = 12.0 if companions else 0.0
                dji_4k_bonus = 6.0 if fname.upper().startswith("DJI_") else 0.0

                kind: str | None = None
                raw_score = 0.0
                if (avg_grad <= -2.2 and avg_mph >= 17.5) or (avg_mph >= 23.0 and avg_grad <= -1.0):
                    if total_turn_deg >= 75.0 or avg_mph >= 25.0 or ele_delta_m <= -25.0:
                        kind = "dynamic_descent"
                        raw_score = (
                            38.0
                            + min(26.0, avg_mph * 0.75)
                            + min(18.0, abs(avg_grad) * 2.4)
                            + min(22.0, total_turn_deg / 14.0)
                            + dual_cam_bonus
                            + dji_4k_bonus
                        )
                elif avg_grad >= 3.8 and avg_mph >= 5.0:
                    if total_turn_deg >= 85.0 or ele_delta_m >= 25.0 or bool(companions):
                        kind = "scenic_climb"
                        raw_score = (
                            36.0
                            + min(24.0, avg_grad * 2.8)
                            + min(24.0, total_turn_deg / 12.0)
                            + min(14.0, max(0.0, ele_delta_m) * 0.25)
                            + dual_cam_bonus
                            + dji_4k_bonus
                        )

                if kind is not None:
                    score_int = min(100, int(round(raw_score)))
                    win_dur = round(w_end - w_start, 1)
                    ele_ft_delta = int(round(ele_delta_m * 3.28084))
                    rounded_mph_milestone = int(5 * round(avg_mph / 5.0)) if avg_mph >= 10.0 else int(round(avg_mph))
                    noun = "winding descent" if kind == "dynamic_descent" else "scenic switchback climb"
                    dual_note = f" + dual-cam intercut with {companions[0]}" if companions else ""
                    cand_obj = {
                        "kind": kind,
                        "clip": fname,
                        "companion_overlap_clip": companions[0] if companions else None,
                        "src_in_s": round(w_start, 1),
                        "dur_s": win_dur,
                        "suggested_swell_dur_s": win_dur,
                        "avg_speed_mph": round(avg_mph, 1),
                        "max_speed_mph": round(max_mph, 1),
                        "avg_grade_pct": round(avg_grad, 1),
                        "elevation_delta_ft": ele_ft_delta,
                        "total_turn_deg": round(total_turn_deg, 1),
                        "curvature_deg_per_km": round(curvature_per_km, 1),
                        "curve_count": curve_count,
                        "dynamic_scenery_score": score_int,
                        "recommendation": (
                            f"Optional {int(round(win_dur))}s VO-free pure-music {noun} on {fname} "
                            f"(~{rounded_mph_milestone} MPH, {avg_grad:+.1f}% grade, {curve_count} sweeping bends / "
                            f"{int(round(total_turn_deg))}° turns{dual_note})"
                        ),
                    }
                    if best_for_clip is None or cand_obj["dynamic_scenery_score"] > best_for_clip["dynamic_scenery_score"]:
                        best_for_clip = cand_obj
            w_start += step_s

        if best_for_clip is not None:
            opportunities.append(best_for_clip)

    opportunities.sort(key=lambda x: (-int(x["dynamic_scenery_score"]), -float(x["dur_s"])))
    return opportunities[:max_results]



def ingest_project_media(
    project_dir: Path,
    genre: str = "auto",
    skip_bleequp_sync: bool = False,
    force_resync: bool = False,
    mark_calibration: Optional[list[str]] = None,
    gpx_anchors: Optional[list[str]] = None,
    apply_anchor_shift: bool = False,
    studio_root: Optional[Path] = None,
    skip_transcribe: bool = False,
    force_transcribe: bool = False,
    transcript_only: bool = False,
    skip_gpx_autofetch: bool = False,
) -> dict[str, Any]:
    """Full Stage 0 media pre-processor: GPX auto-fetch, HEIC->JPG, ranger-sync, synchronized Whisper transcript.md, Storyboard sync, and manifest creation."""
    p_dir = project_dir.expanduser().resolve()
    root = (studio_root or get_studio_root()).expanduser().resolve()
    proxy_dir = p_dir / ".proxies"

    if not transcript_only:
        try:
            from agvs_core.filmcraft_env import verify_filmcraft_environment

            verify_filmcraft_environment(auto_sync_cli=True, check_remote=False)
        except Exception as exc:
            print(f"FilmCraft check warning: {exc}")

    ensure_ride_gpx_if_missing(p_dir, skip_autofetch=skip_gpx_autofetch)
    if not transcript_only:
        convert_heic_to_jpg(p_dir)
    run_bleequp_ranger_sync_if_needed(p_dir, skip_bleequp_sync, force_resync)

    primary_gpx, archival_gpx = select_primary_ride_gpx(p_dir, project_name=p_dir.name)
    gpx_files = ([primary_gpx] + archival_gpx) if primary_gpx else []
    gpx_points, total_km, total_elev_m = parse_gpx_with_summary(primary_gpx) if primary_gpx else ([], 0.0, 0.0)

    def _is_raw_capture(f: Path) -> bool:
        if not f.is_file() or f.name.startswith("."):
            return False
        if f.suffix.lower() not in (".mp4", ".mov", ".jpg", ".jpeg", ".tif", ".tiff", ".png"):
            return False
        if f.name.startswith(("bookend_intro_", "bookend_outro_")) or "_spotlight_4K" in f.name:
            return False
        return True

    import concurrent.futures

    def _probe_raw_folder_parallel() -> list[dict[str, Any]]:
        raw_files = [f for f in sorted(p_dir.iterdir()) if _is_raw_capture(f)]
        do_proxies = not transcript_only
        if len(raw_files) <= 1:
            return [probe_media_file(f, proxy_dir, extract_proxies=do_proxies) for f in raw_files]
        proxy_dir.mkdir(parents=True, exist_ok=True)
        n_workers = get_local_media_workers(len(raw_files))
        with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as ex:
            return list(ex.map(lambda f: probe_media_file(f, proxy_dir, extract_proxies=do_proxies), raw_files))

    media_items = _probe_raw_folder_parallel()
    if not skip_bleequp_sync and not transcript_only and verify_and_refine_bleequp_stop_sync(p_dir, gpx_points, media_items, proxy_dir):
        media_items = _probe_raw_folder_parallel()

    detected_genre = detect_genre(genre, gpx_points, media_items)
    calib_set = {Path(x).name.lower() for x in (mark_calibration or [])}
    for item in media_items:
        if item["filename"].lower() in calib_set:
            item["calibration_clock_only"] = True
            item["exclude_from_timeline"] = True
        item["editorial"] = compute_editorial_guidance(item, detected_genre, gpx_points)

    media_items.sort(key=lambda m: ((parse_media_utc(m, gpx_points) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)).timestamp(), m.get("filename", "")))

    year_match = re.match(r"^(20\d{2}|19\d{2})", p_dir.name)
    year_folder = year_match.group(1) if year_match else str(dt.date.today().year)
    catalog_dir = root / "04_Project_Catalog" / year_folder / p_dir.name
    catalog_dir.mkdir(parents=True, exist_ok=True)

    cat_manifest_path = catalog_dir / "project_manifest.json"
    saved_anchors: list[dict[str, Any]] = []
    if cat_manifest_path.exists():
        try:
            old_manifest = json.loads(cat_manifest_path.read_text(encoding="utf-8"))
            saved_anchors = list(old_manifest.get("visual_gpx_anchors") or [])
            old_by_name = {m.get("filename", "").lower(): m for m in (old_manifest.get("media_inventory") or [])}
            for item in media_items:
                prev = old_by_name.get(item.get("filename", "").lower())
                if prev:
                    if "sub_clips" in prev and "subclips" not in prev:
                        prev["subclips"] = prev.pop("sub_clips")
                    for preserve_key in (
                        "subclips",
                        "landmarks",
                        "visual_summary",
                        "subclip_indexed_at",
                        "exclude_from_timeline",
                        "calibration_clock_only",
                        "visual_gpx_anchor",
                    ):
                        if preserve_key in prev and preserve_key not in item:
                            item[preserve_key] = prev[preserve_key]
        except Exception:
            pass

    parsed_cli_anchors = [parse_gpx_anchor_spec(s) for s in (gpx_anchors or [])]
    merged_anchor_map: dict[tuple[str, float], dict[str, Any]] = {}
    for a in saved_anchors + parsed_cli_anchors:
        key = (Path(str(a.get("clip", ""))).name.lower(), round(float(a.get("clip_offset_s", 0.0)), 2))
        merged_anchor_map[key] = a
    verified_anchors = verify_visual_gpx_anchors(media_items, gpx_points, list(merged_anchor_map.values()))

    if apply_anchor_shift and verified_anchors:
        drifted = [a for a in verified_anchors if abs(float(a.get("residual_clock_drift_s", 0.0))) > 5.0]
        sync_bin = find_binary("ranger-sync", required=False) or find_binary("bleequp-ranger-sync", required=False)
        if drifted and sync_bin:
            median_shift = int(round(sorted(float(a["residual_clock_drift_s"]) for a in drifted)[len(drifted) // 2]))
            bleequp_names = [m["filename"] for m in media_items if is_bleequp_filename(m["filename"])]
            if bleequp_names and median_shift != 0:
                spec = f"{','.join(bleequp_names)}:{median_shift:+d}s"
                subprocess.run(
                    [
                        sync_bin,
                        "apply",
                        str(p_dir),
                        "--shift-files",
                        spec,
                        "--rename-shifted",
                        "--write-filesystem",
                        "--overwrite-original",
                    ],
                    check=False,
                )
                media_items = _probe_raw_folder_parallel()
                for item in media_items:
                    if item["filename"].lower() in calib_set:
                        item["calibration_clock_only"] = True
                        item["exclude_from_timeline"] = True
                    item["editorial"] = compute_editorial_guidance(item, detected_genre, gpx_points)
                media_items.sort(key=lambda m: ((parse_media_utc(m, gpx_points) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)).timestamp(), m.get("filename", "")))
                verified_anchors = verify_visual_gpx_anchors(media_items, gpx_points, list(merged_anchor_map.values()))

    storyboard_file, storyboard_status = sync_storyboard_non_destructive(
        p_dir, catalog_dir, genre=detected_genre, media_items=media_items
    )

    # Full word-for-word synchronized speech transcription across all synced cameras BEFORE scene selection
    if not skip_transcribe and any(m.get("media_type") == "video" for m in media_items):
        try:
            from agvs_core.roadtrip_offline import transcribe_project_offline

            transcribe_project_offline(
                p_dir,
                force=force_transcribe,
                studio_root=root,
                write_markdown=True,
                media_items=media_items,
                gpx_points=gpx_points,
                gpx_file_name=gpx_files[0].name if gpx_files else None,
            )
        except Exception as exc:
            print(f"Note: Speech transcription warning ({exc})")

    from agvs_core.music_catalog import recommend_music_tracks

    multi_cam_overlaps = detect_multi_camera_overlaps(media_items, gpx_points)
    offline_tx_map: dict[str, list[dict[str, Any]]] = {}
    offline_tx_lang: dict[str, str] = {}
    offline_tx_file = proxy_dir / "offline_transcripts.json"
    if offline_tx_file.exists():
        try:
            raw_tx = json.loads(offline_tx_file.read_text(encoding="utf-8"))
            if isinstance(raw_tx, dict):
                for k_fn, v_tx in raw_tx.items():
                    if isinstance(v_tx, dict) and isinstance(v_tx.get("segments"), list):
                        if v_tx["segments"]:
                            offline_tx_map[k_fn] = v_tx["segments"]
                            offline_tx_lang[k_fn] = str(v_tx.get("language") or "en")
                    elif isinstance(v_tx, list) and v_tx:
                        offline_tx_map[k_fn] = v_tx
        except Exception:
            pass
    for item in media_items:
        fn_item = str(item.get("filename") or "")
        if fn_item in offline_tx_map:
            item["offline_dialogue_lang"] = offline_tx_lang.get(fn_item, "en")
            item["offline_dialogue_segments"] = offline_tx_map[fn_item]

    mine_continuous_roll_subclip_anchors(
        media_items,
        multi_camera_overlaps=multi_cam_overlaps,
        transcripts_by_file=offline_tx_map,
    )
    music_swell_opps = detect_scenic_music_swell_opportunities(
        media_items,
        gpx_points,
        multi_camera_overlaps=multi_cam_overlaps,
    )

    from agvs_core.telemetry_gpx import load_project_telemetry

    proj_tel = load_project_telemetry(primary_gpx if primary_gpx else p_dir, project_name=p_dir.name)
    fit_file_names = [fp.name for fp in (proj_tel.get("fit_files") or [])]
    serialized_laps = [
        {
            "lap_number": lp["lap_number"],
            "start_time_utc": lp["start_time_utc"].isoformat(),
            "end_time_utc": lp["end_time_utc"].isoformat(),
            "duration_s": lp["duration_s"],
            "elapsed_time_s": lp["elapsed_time_s"],
            "distance_mi": round(float(lp["distance_mi"]), 2),
            "distance_km": round(float(lp["distance_km"]), 2),
            "avg_speed_mph": lp["avg_speed_mph"],
            "max_speed_mph": lp["max_speed_mph"],
            "avg_power_w": lp.get("avg_power_w"),
            "max_power_w": lp.get("max_power_w"),
            "avg_hr_bpm": lp.get("avg_hr_bpm"),
            "max_hr_bpm": lp.get("max_hr_bpm"),
            "lap_trigger": lp.get("lap_trigger"),
        }
        for lp in (proj_tel.get("laps") or [])
    ]

    transcript_rel = "transcript.md" if (p_dir / "transcript.md").exists() else None
    manifest: dict[str, Any] = {
        "project_name": p_dir.name,
        "year_bucket": year_folder,
        "raw_media_folder": f"{year_folder}/{p_dir.name}",
        "catalog_project_dir": f"04_Project_Catalog/{year_folder}/{p_dir.name}",
        "storyboard_file": storyboard_file,
        "storyboard_status": storyboard_status,
        "transcript_file": transcript_rel,
        "proxy_thumbnails_dir": ".proxies",
        "detected_genre": detected_genre,
        "gpx_file": gpx_files[0].name if gpx_files else None,
        "archival_gpx_files": [g.name for g in archival_gpx],
        "garmin_fit_files": fit_file_names,
        "ride_laps": serialized_laps,
        "visual_gpx_anchors": verified_anchors,
        "multi_camera_overlaps": multi_cam_overlaps,
        "music_swell_opportunities": music_swell_opps,
        "music_library_root": "03_Audio_Library/01_Curated_BGM",
        "recommended_music_candidates": recommend_music_tracks(detected_genre, studio_root=root, allow_online_probe=False),
        "project_summary": {
            "total_distance_mi": round(total_km * 0.621371, 1),
            "total_elevation_gain_ft": int(round(total_elev_m * 3.28084)),
            "total_distance_km": total_km,
            "total_elevation_gain_m": total_elev_m,
            "max_speed_mph": proj_tel.get("max_speed_mph", 0.0),
            "max_speed_kmh": proj_tel.get("max_speed_kmh", 0.0),
            "telemetry_speed_source": proj_tel.get("speed_source", "none"),
            "garmin_fit_fused": bool(fit_file_names),
            "laps_count": len(serialized_laps),
            "total_media_files": len(media_items),
            "video_count": sum(1 for m in media_items if m["media_type"] == "video"),
            "still_count": sum(1 for m in media_items if m["media_type"] == "still"),
            "voiced_video_count": len(offline_tx_map),
        },
        "media_inventory": media_items,
    }

    serialized = json.dumps(manifest, indent=2, ensure_ascii=False)
    cat_manifest_path.write_text(serialized, encoding="utf-8")
    (p_dir / "project_manifest.json").write_text(serialized, encoding="utf-8")
    try:
        from agvs_core.title_sync import record_project_conversation_id

        record_project_conversation_id(cat_dir)
    except Exception:
        pass
    print(f"Created {cat_manifest_path} [Genre: {detected_genre} | Storyboard: {storyboard_status}] ({len(media_items)} items).")

    if not transcript_only:
        try:
            from agvs_core.ai_creative import process_project_subclips

            process_project_subclips(p_dir, studio_root=root)
        except Exception as exc:
            print(f"Note: Subclip indexing skipped ({exc})")

    return manifest


def ingest_cli_main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Universal media, Storyboard.md, synchronized Whisper transcript & telemetry ingestion for Antigravity.")
    parser.add_argument("--project-dir", required=True, help="Path to raw media folder")
    parser.add_argument("--genre", default="auto", choices=["auto", "cycling_ride", "hike_outdoor", "social_event", "archival_slideshow"])
    parser.add_argument("--skip-bleequp-sync", action="store_true")
    parser.add_argument("--force-resync", action="store_true")
    parser.add_argument("--mark-calibration", nargs="*", default=[])
    parser.add_argument(
        "--gpx-anchor",
        action="append",
        default=[],
        help="Visual landmark GPX anchor `CLIP[@SEC]=LAT,LON[:LABEL]` verified right at ingest time",
    )
    parser.add_argument(
        "--apply-anchor-shift",
        action="store_true",
        help="Automatically apply ranger-sync shift if visual GPX anchors detect >5s residual clock drift",
    )
    parser.add_argument(
        "--transcript-only",
        action="store_true",
        help="Fast post-ride transcript mode: sync camera clocks + auto-fetch Strava GPX + write synchronized transcript.md (skipping proxy strips & cloud vision)",
    )
    parser.add_argument("--skip-transcribe", action="store_true", help="Skip automatic Metal whisper-cli transcription")
    parser.add_argument("--force-transcribe", action="store_true", help="Force re-transcription even if cached in .proxies/offline_transcripts.json")
    parser.add_argument("--skip-gpx-autofetch", action="store_true", help="Skip automatic Strava 1Hz GPX download when no .gpx exists")
    parser.add_argument("--studio-root", default=str(STUDIO_ROOT))
    args = parser.parse_args(argv)

    ingest_project_media(
        project_dir=Path(args.project_dir),
        genre=args.genre,
        skip_bleequp_sync=args.skip_bleequp_sync,
        force_resync=args.force_resync,
        mark_calibration=args.mark_calibration,
        gpx_anchors=args.gpx_anchor,
        apply_anchor_shift=args.apply_anchor_shift,
        studio_root=Path(args.studio_root),
        skip_transcribe=args.skip_transcribe,
        force_transcribe=args.force_transcribe,
        transcript_only=args.transcript_only,
        skip_gpx_autofetch=args.skip_gpx_autofetch,
    )
