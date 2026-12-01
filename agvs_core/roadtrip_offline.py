"""
agvs_core/roadtrip_offline.py
Offline & Low-Connectivity Road-Trip Engine for Antigravity Video Studio.

Provides 100% local, zero-internet capabilities on Apple Silicon:
1. Pre-caching Esri `World_Topo_Map` tiles (`zoom` 10..15) for GPX routes (`bookends.py`).
2. Local Metal GPU speech-to-text transcription (`whisper-cli` + `ggml-large-v3-turbo.bin`)
   for spoken EN/RU/UA/ES camera dialogue with exact timestamps -> `.proxies/offline_transcripts.json`.
3. Local Vision + Multilingual LLM (`ollama` `gemma3:12b` on `127.0.0.1:11434`) fallback for:
   - Contact-strip subclip & landmark indexing (`_subclips.json`) when Gemini API is offline.
   - Offline `Storyboard.md` narrative draft generation in highway dead zones.
4. Backlog & offline readiness status dashboard.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import find_binary, get_cache_dir, get_exports_dir, get_hot_media_dir, get_studio_root
from agvs_core.export_cleanup import verify_project_publish_completion
from agvs_core.telemetry_gpx import parse_gpx_with_summary, select_primary_ride_gpx

DEFAULT_WHISPER_MODEL = Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo.bin"
DEFAULT_OLLAMA_MODEL = "gemma3:12b"
OLLAMA_API_URL = "http://127.0.0.1:11434/api/generate"


def to_mercator_pixels(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    lat_r = math.radians(max(-85.0511, min(85.0511, lat)))
    n = 2.0**zoom
    x = (lon + 180.0) / 360.0 * n * 256.0
    y = (1.0 - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi) / 2.0 * n * 256.0
    return x, y


def precache_gpx_topo_tiles(
    gpx_file: Path,
    cache_dir: Optional[Path] = None,
    zooms: tuple[int, ...] = (10, 11, 12, 13, 14, 15),
) -> dict[str, int]:
    """
    Pre-downloads Esri `World_Topo_Map` tiles covering `gpx_file` into `~/Movies/Cache_And_Previews/`
    using the exact `esri_topo_{zoom}_{x}_{y}.jpg` naming convention expected by `agvs_core.bookends`.
    """
    target_cache = (cache_dir or get_cache_dir()).expanduser().resolve()
    target_cache.mkdir(parents=True, exist_ok=True)
    pts, *_ = parse_gpx_with_summary(gpx_file)
    if not pts:
        return {"already_cached": 0, "downloaded": 0, "failed": 0}

    lats = [p["lat"] for p in pts]
    lons = [p["lon"] for p in pts]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    lat_pad = max((max_lat - min_lat) * 0.38, 0.012)
    lon_pad = max((max_lon - min_lon) * 0.45, 0.018)
    b_min_lat, b_max_lat = min_lat - lat_pad, max_lat + lat_pad
    b_min_lon, b_max_lon = min_lon - lon_pad, max_lon + lon_pad

    already = 0
    downloaded = 0
    failed = 0
    for zoom in zooms:
        px0, py0 = to_mercator_pixels(b_max_lat, b_min_lon, zoom)
        px1, py1 = to_mercator_pixels(b_min_lat, b_max_lon, zoom)
        tx0, ty0 = max(0, int(px0 // 256) - 1), max(0, int(py0 // 256) - 1)
        max_tile = (1 << zoom) - 1
        tx1, ty1 = min(max_tile, int(px1 // 256) + 1), min(max_tile, int(py1 // 256) + 1)
        # Guard against huge tile explosions at z=15 on 100km rides
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 120:
            continue
        for x in range(tx0, tx1 + 1):
            for y in range(ty0, ty1 + 1):
                tile_file = target_cache / f"esri_topo_{zoom}_{x}_{y}.jpg"
                if tile_file.exists() and tile_file.stat().st_size > 200:
                    already += 1
                    continue
                url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{zoom}/{y}/{x}"
                req = urllib.request.Request(url, headers={"User-Agent": "AntigravityVideoStudio/3.0"})
                try:
                    with urllib.request.urlopen(req, timeout=6) as resp:
                        tile_file.write_bytes(resp.read())
                    downloaded += 1
                except Exception:
                    failed += 1
    return {"already_cached": already, "downloaded": downloaded, "failed": failed}


def is_ollama_available(timeout_s: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def analyze_strip_via_ollama(
    strip_path: Path,
    duration_s: float,
    model: str = DEFAULT_OLLAMA_MODEL,
) -> dict[str, Any]:
    """
    Offline fallback for `agvs_core.ai_creative.analyze_clip_strip` using local Ollama vision.
    Produces canonical `{"sub_events": [...], "landmarks": [...]}` JSON with zero internet.
    """
    if not strip_path.exists() or not is_ollama_available():
        return {}
    import io
    from PIL import Image

    with Image.open(strip_path) as im:
        im_rgb = im.convert("RGB")
        im_rgb.thumbnail((1280, 1280))
        buf = io.BytesIO()
        im_rgb.save(buf, format="JPEG", quality=82)
        img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    step = duration_s / 6.0
    frame_times = ", ".join(f"Frame {i+1}={i*step:.1f}s" for i in range(6))
    prompt = (
        f"This 3x2 contact sheet shows 6 chronological frames ({frame_times}) across a {duration_s:.1f}s video clip. "
        "Break it into 1 to 4 concise chronological sub_events and list any recognizable landmarks/signs. "
        "Return ONLY valid JSON matching this exact schema:\n"
        '{"sub_events": [{"segment": [0.0, 12.0], "description": "..."}], '
        '"landmarks": [{"name": "...", "type": "sign|building|cafe|beach", "timestamp_range": [0.0, 5.0], "details": "..."}]}'
    )
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "images": [img_b64],
            "format": "json",
            "stream": False,
            "keep_alive": "5m",
        }
    ).encode("utf-8")
    req = urllib.request.Request(OLLAMA_API_URL, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        parsed = json.loads(body.get("response", "{}"))
        if isinstance(parsed, dict) and ("sub_events" in parsed or "landmarks" in parsed):
            return parsed
    except Exception as exc:
        print(f"Warning: Local Ollama vision strip analysis failed for {strip_path.name}: {exc}", file=sys.stderr)
    return {}


def transcribe_clip_whisper_cpp(
    video_path: Path,
    model_path: Path = DEFAULT_WHISPER_MODEL,
    language: str = "auto",
) -> dict[str, Any]:
    """
    Extracts 16 kHz mono WAV via `ffmpeg` and transcribes camera dialogue locally on Apple M5 Metal GPU
    via `whisper-cli` (`whisper.cpp`). Works 100% offline across RU / UA / EN / ES.
    """
    whisper_bin = shutil.which("whisper-cli") or find_binary("whisper-cli", required=False)
    ffmpeg_bin = find_binary("ffmpeg")
    if not whisper_bin or not model_path.exists():
        return {"error": f"whisper-cli or model {model_path} not found"}

    with tempfile.TemporaryDirectory(prefix="agvs_whisper_") as tmpdir:
        tmp = Path(tmpdir)
        wav_path = tmp / "audio_16k.wav"
        out_prefix = tmp / "transcript"
        proc_ff = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            capture_output=True,
            text=True,
        )
        if proc_ff.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 4096:
            return {"language": "none", "segments": [], "full_text": ""}

        cmd = [
            whisper_bin,
            "-m",
            str(model_path),
            "-f",
            str(wav_path),
            "-l",
            language,
            "-oj",
            "-of",
            str(out_prefix),
            "-np",
        ]
        subprocess.run(cmd, capture_output=True, text=True)
        json_out = Path(f"{out_prefix}.json")
        if not json_out.exists():
            return {"language": "unknown", "segments": [], "full_text": ""}

        raw = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
        detected_lang = raw.get("result", {}).get("language", language)
        if detected_lang == "uk":
            detected_lang = "ua"  # Studio ISO convention
        if detected_lang not in {"en", "ru", "ua", "es", "ca", "de", "fr", "it"}:
            return {"language": "none", "segments": [], "full_text": ""}

        hallucination_phrases = {
            "thank you.",
            "thanks for watching!",
            "субтитры делал dimatorzok",
            "продолжение следует...",
            "редактор субтитров а.семкин корректор а.егорова",
            "подписывайтесь на наш канал",
            "дякую за перегляд!",
            "[blank_audio]",
            "(wind blowing)",
            "[музика]",
            "[музыка]",
            "[music]",
        }
        hallucination_substrings = (
            "dimatorzok",
            "субтитры",
            "продолжение следует",
            "подписывайтесь",
            "дякую за перегляд",
            "thanks for watching",
        )
        segments: list[dict[str, Any]] = []
        for item in raw.get("transcription", []):
            txt = str(item.get("text") or "").strip()
            low_t = txt.lower()
            if not txt or low_t in hallucination_phrases or any(sub in low_t for sub in hallucination_substrings):
                continue
            offsets = item.get("offsets", {})
            t0 = round(float(offsets.get("from", 0)) / 1000.0, 2)
            t1 = round(float(offsets.get("to", 0)) / 1000.0, 2)
            segments.append({"start_s": t0, "end_s": t1, "text": txt})

        full_text = " ".join(s["text"] for s in segments).strip()
        return {
            "language": detected_lang if segments else "none",
            "segments": segments,
            "full_text": full_text,
        }


def transcribe_project_offline(
    project_dir: Path,
    force: bool = False,
    model_path: Path = DEFAULT_WHISPER_MODEL,
    studio_root: Optional[Path] = None,
) -> Path:
    """
    Transcribes all video clips in `project_dir` locally with `whisper-cli` and caches results in
    `<project_dir>/.proxies/offline_transcripts.json` (plus updates `project_manifest.json`).
    """
    root = studio_root or get_studio_root()
    project_dir = project_dir.expanduser().resolve()
    proxy_dir = project_dir / ".proxies"
    proxy_dir.mkdir(parents=True, exist_ok=True)
    out_json = proxy_dir / "offline_transcripts.json"

    existing: dict[str, Any] = {}
    if out_json.exists() and not force:
        try:
            existing = json.loads(out_json.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    clips = sorted(
        [
            p
            for p in project_dir.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in {".mp4", ".mov", ".m4v"}
        ]
    )
    for clip in clips:
        if not force and clip.name in existing and "segments" in existing[clip.name]:
            continue
        print(f"  [Whisper M5 Offline] Transcribing {clip.name} ...")
        res = transcribe_clip_whisper_cpp(clip, model_path=model_path)
        existing[clip.name] = res
        if res.get("full_text"):
            print(f"    -> [{res.get('language')}] {res['full_text'][:110]}")

    out_json.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Also enrich project_manifest.json so /storyboard sees dialogue immediately without re-probing
    manifest_path = project_dir / "project_manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for item in manifest.get("media_inventory") or manifest.get("media_items", []):
                fname = item.get("filename")
                if fname in existing and existing[fname].get("segments"):
                    item["offline_dialogue_lang"] = existing[fname].get("language")
                    item["offline_dialogue_segments"] = existing[fname].get("segments")
            serialized = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
            manifest_path.write_text(serialized, encoding="utf-8")
            for cat_mf in (root / "04_Project_Catalog").glob(f"*/{project_dir.name}/project_manifest.json"):
                if cat_mf.resolve() != manifest_path.resolve():
                    cat_mf.write_text(serialized, encoding="utf-8")
        except Exception:
            pass

    return out_json


def draft_storyboard_offline_ollama(
    project_dir: Path,
    user_notes: str = "",
    model: str = DEFAULT_OLLAMA_MODEL,
    studio_root: Optional[Path] = None,
) -> Path:
    """
    Uses local `ollama` (`gemma3:12b`) + cached `project_manifest.json` + `offline_transcripts.json`
    to draft a narrative Storyboard outline completely offline (0 bars of signal).
    """
    root = studio_root or get_studio_root()
    project_dir = project_dir.expanduser().resolve()
    manifest_path = project_dir / "project_manifest.json"
    transcripts_path = project_dir / ".proxies" / "offline_transcripts.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    transcripts = json.loads(transcripts_path.read_text(encoding="utf-8")) if transcripts_path.exists() else {}

    summary_lines = [f"Project: {project_dir.name}", f"Genre: {manifest.get('detected_genre', 'auto')}"]
    if manifest.get("gpx_summary"):
        gs = manifest["gpx_summary"]
        summary_lines.append(
            f"GPX Route: {gs.get('distance_mi')} mi ({gs.get('distance_km')} km), "
            f"Elev Gain: {gs.get('elevation_gain_ft')} ft ({gs.get('elevation_gain_m')} m)"
        )
    if user_notes:
        summary_lines.append(f"Creator Notes: {user_notes}")

    summary_lines.append("\nChronological Clips & Spoken Camera Dialogue:")
    for item in manifest.get("media_inventory") or manifest.get("media_items", []):
        fname = item.get("filename", "")
        dur = item.get("duration_s", 0)
        sub_desc = "; ".join(
            f"{s.get('segment')}: {s.get('description')}" for s in (item.get("subclips") or [])[:3]
        )
        tr = transcripts.get(fname, {}).get("full_text", "")
        lang = transcripts.get(fname, {}).get("language", "")
        line = f"- {fname} ({item.get('media_type')}, {dur}s)"
        if sub_desc:
            line += f" | Visuals: {sub_desc}"
        if tr:
            line += f" | Spoken [{lang}]: \"{tr}\""
        summary_lines.append(line)

    prompt = (
        "You are assisting Alexander Komlik's Antigravity Video Studio offline on a road trip.\n"
        "Based on the media inventory and spoken camera dialogue below, propose:\n"
        "1. Three candidate Controlling Ideas (Сверхзадача) for the short 2-3 minute film.\n"
        "2. Hook-first Title options in English (Imperial units: mi/ft/mph), Ukrainian (Metric: km/m), and Russian (Metric: km/m).\n"
        "3. A crisp Scene-by-Scene cut plan respecting live camera dialogue (never overlap same-language VO over live speech).\n"
        "4. Draft Voice-Over cues in EN (Imperial) and RU (Metric).\n\n"
        + "\n".join(summary_lines)
    )
    payload = json.dumps(
        {"model": model, "prompt": prompt, "stream": False, "keep_alive": "5m"}
    ).encode("utf-8")
    req = urllib.request.Request(OLLAMA_API_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    draft_md = body.get("response", "").strip()

    draft_path = project_dir / "Storyboard_Offline_Draft.md"
    draft_path.write_text(f"# Offline Storyboard Draft: {project_dir.name}\n\n{draft_md}\n", encoding="utf-8")
    for cat_dir in (root / "04_Project_Catalog").glob(f"*/{project_dir.name}"):
        if cat_dir.is_dir():
            (cat_dir / "Storyboard_Offline_Draft.md").write_text(
                f"# Offline Storyboard Draft: {project_dir.name}\n\n{draft_md}\n",
                encoding="utf-8",
            )
    return draft_path


def print_roadtrip_status(year: str = "2026", studio_root: Optional[Path] = None) -> None:
    root = studio_root or get_studio_root()
    movies_year = get_hot_media_dir() / year
    cat_year = root / "04_Project_Catalog" / year
    exp_year = get_exports_dir() / year

    print("=== AGVS ROAD-TRIP & BACKLOG READINESS ===")
    print(f"  Whisper Metal GPU Model : {'READY' if DEFAULT_WHISPER_MODEL.exists() else 'MISSING'} ({DEFAULT_WHISPER_MODEL.name})")
    print(f"  Local Ollama Server     : {'ONLINE (127.0.0.1:11434)' if is_ollama_available() else 'OFFLINE'}")
    tile_count = len(list(get_cache_dir().glob("esri_topo_*.jpg"))) if get_cache_dir().exists() else 0
    print(f"  Cached Esri Topo Tiles  : {tile_count} tiles in {get_cache_dir()}")

    print(f"\n=== {year} UNPUBLISHED / IN-PROGRESS BACKLOG ===")
    all_names = sorted(
        {p.name for p in (movies_year.iterdir() if movies_year.exists() else []) if p.is_dir()}
        | {p.name for p in (cat_year.iterdir() if cat_year.exists() else []) if p.is_dir()}
    )
    for name in all_names:
        mdir = movies_year / name
        cdir = cat_year / name
        status = verify_project_publish_completion(cdir, studio_root=root) if cdir.exists() else {"ready_to_clean": False, "yt_ok": False, "flickr_ok": False}
        if status["ready_to_clean"]:
            continue
        has_proxies = (mdir / ".proxies").exists()
        has_tr = (mdir / ".proxies" / "offline_transcripts.json").exists()
        has_fcproj = any(cdir.glob("*.fcproj")) if cdir.exists() else False
        has_mp4 = any(exp_year.glob(f"{name}*.mp4")) if exp_year.exists() else False
        stage = []
        stage.append("proxies:OK" if has_proxies else "UN-INGESTED")
        if has_tr:
            stage.append("whisper:OK")
        if has_fcproj:
            stage.append("fcproj:OK")
        if has_mp4:
            stage.append("4K_MP4:READY")
        if status["yt_ok"] and not status["flickr_ok"]:
            stage.append("YT:LIVE (needs Flickr)")
        print(f"  • {name:<34} -> {', '.join(stage)}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AGVS Offline Road-Trip Toolkit (Whisper Metal + Ollama Vision + Topo Cache)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stat = sub.add_parser("status", help="Show offline readiness and unpublished video backlog")
    p_stat.add_argument("--year", default="2026")

    p_tr = sub.add_parser("transcribe", help="Transcribe all clips in a folder offline via Metal whisper-cli")
    p_tr.add_argument("project_dir", type=Path)
    p_tr.add_argument("--force", action="store_true")

    p_draft = sub.add_parser("draft-storyboard", help="Draft Storyboard outline 100%% offline using local Ollama")
    p_draft.add_argument("project_dir", type=Path)
    p_draft.add_argument("--notes", default="", help="Optional 1-3 line story notes")
    p_draft.add_argument("--model", default=DEFAULT_OLLAMA_MODEL)

    p_tiles = sub.add_parser("precache-tiles", help="Pre-download Esri topo map tiles for all GPX files in ~/Movies/YEAR")
    p_tiles.add_argument("--year", default="2026")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print_roadtrip_status(year=args.year)
    elif args.cmd == "transcribe":
        out = transcribe_project_offline(args.project_dir, force=args.force)
        print(f"Saved offline transcripts to: {out}")
    elif args.cmd == "draft-storyboard":
        out = draft_storyboard_offline_ollama(args.project_dir, user_notes=args.notes, model=args.model)
        print(f"Saved offline Storyboard draft to: {out}")
    elif args.cmd == "precache-tiles":
        movies_year = get_hot_media_dir() / args.year
        total_dl = 0
        total_cached = 0
        for gpx in sorted(movies_year.glob("*/*.gpx")):
            stats = precache_gpx_topo_tiles(gpx)
            total_dl += stats["downloaded"]
            total_cached += stats["already_cached"]
            print(f"  [Topo Cache] {gpx.parent.name}/{gpx.name}: +{stats['downloaded']} new ({stats['already_cached']} cached)")
        print(f"Done! {total_dl} new Esri topo tiles downloaded ({total_cached + total_dl} ready offline).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
