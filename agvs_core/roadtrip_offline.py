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
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import (
    apply_background_media_qos,
    find_binary,
    get_cache_dir,
    get_exports_dir,
    get_ffmpeg_threads_per_worker,
    get_hot_media_dir,
    get_local_media_workers,
    get_studio_root,
    get_whisper_cpu_threads,
    get_whisper_gpu_workers,
)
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


_HALLUCINATION_PHRASES = {
    "thank you.",
    "thank you",
    "thanks for watching!",
    "thanks for watching.",
    "thank you for watching.",
    "thank you for watching!",
    "you",
    "you.",
    "bye.",
    "bye!",
    ".",
    "...",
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
    "(music)",
}
_HALLUCINATION_SUBSTRINGS = (
    "dimatorzok",
    "субтитры",
    "продолжение следует",
    "подписывайтесь",
    "дякую за перегляд",
    "thanks for watching",
    "thank you for watching",
    "see you in the next couple of minutes",
    "see you in the next video",
    "amara.org",
    "mbc 뉴스",
)


def _clean_segment_text(raw_text: str) -> str:
    """Strips Whisper non-speech sound-effect markers (`*music*`, `*shrie*`, `[music]`) and intra-line 3x+ stutters."""
    import re

    txt = re.sub(r"\*[^*]{1,32}\*", " ", str(raw_text or ""))
    txt = re.sub(r"\[(?:music|музыка|музика|blank_audio|applause|laughter|wind[^\]]*)\]", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\((?:wind[^\)]*|music|applause|laughter|sighs?)\)", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s+", " ", txt).strip(" \t\r\n-")
    if not txt:
        return ""
    # Collapse 3+ consecutive repetitions of any 1..12-word phrase within a single segment
    txt = re.sub(
        r"\b(\w+(?:[\s,.'’-]+\w+){0,11})(?:[\s,.!?-]+\1){2,}\b",
        r"\1",
        txt,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", txt).strip()


def _norm_loop_key(text: str) -> str:
    import re

    s = re.sub(r"[^a-zа-яіїєґ0-9]+", " ", text.lower()).strip()
    s = re.sub(r"^(?:and|so|uh|um|well)\s+", "", s).strip()
    return s


def _sanitize_whisper_segments(raw_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Removes Whisper non-speech markers (`*shrie*`, `*music*`), known YouTube silence hallucinations,
    and multi-segment autoregressive wind-roar repetition loops (`"And we're about to kick the sprints."` x 40).
    """
    import difflib

    cleaned: list[dict[str, Any]] = []
    recent_keys: list[str] = []

    for seg in raw_segments or []:
        txt = _clean_segment_text(str(seg.get("text") or ""))
        if not txt:
            continue
        low_t = txt.lower().strip()
        if low_t in _HALLUCINATION_PHRASES or any(sub in low_t for sub in _HALLUCINATION_SUBSTRINGS):
            continue
        key = _norm_loop_key(txt)
        if not key:
            continue

        # Detect consecutive or sliding-window autoregressive decoder loop
        is_loop_dup = False
        if recent_keys:
            if key == recent_keys[-1]:
                is_loop_dup = True
            elif len(key) >= 14 and difflib.SequenceMatcher(None, recent_keys[-1], key).ratio() >= 0.86:
                is_loop_dup = True
            elif len(key) >= 10 and sum(1 for k in recent_keys[-4:] if k == key or (len(k) >= 14 and difflib.SequenceMatcher(None, k, key).ratio() >= 0.86)) >= 1:
                is_loop_dup = True

        recent_keys.append(key)
        if is_loop_dup:
            continue

        t0 = round(float(seg.get("start_s", 0.0)), 2)
        t1 = round(max(t0 + 0.1, float(seg.get("end_s", t0 + 0.5))), 2)
        cleaned.append({"start_s": t0, "end_s": t1, "text": txt})

    return cleaned


def _extract_16k_wav_for_whisper(ffmpeg_bin: str, video_path: Path, wav_path: Path) -> bool:
    """Extracts 16 kHz mono PCM WAV from primary audio stream (`0:a:0`) with light 100 Hz wind-rumble cut under Utility QoS."""
    tpw = str(get_ffmpeg_threads_per_worker())
    proc_ff = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-threads",
            tpw,
            "-i",
            str(video_path),
            "-map",
            "0:a:0?",
            "-vn",
            "-af",
            "highpass=f=100",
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
        check=False,
        preexec_fn=apply_background_media_qos if os.name == "posix" else None,
    )
    if proc_ff.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 4096:
        return False
    # Fast (<1ms) pure-Python silence check so dead-silent clips skip Whisper completely
    try:
        import array
        import wave

        with wave.open(str(wav_path), "rb") as wf:
            raw_pcm = wf.readframes(wf.getnframes())
        if len(raw_pcm) < 3200:
            return False
        samples = array.array("h")
        samples.frombytes(raw_pcm[: (len(raw_pcm) // 2) * 2])
        step = max(1, len(samples) // 32000)
        peak = max((abs(samples[i]) for i in range(0, len(samples), step)), default=0)
        if peak < 180:  # < -45 dBFS peak -> pure digital silence
            return False
    except Exception:
        pass
    return True


def _parse_whisper_json_output(json_out: Path, fallback_lang: str = "auto") -> dict[str, Any]:
    if not json_out.exists():
        return {"language": "unknown", "segments": [], "full_text": ""}
    raw = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
    detected_lang = raw.get("result", {}).get("language", fallback_lang)
    if detected_lang == "uk":
        detected_lang = "ua"  # Studio ISO convention
    if detected_lang not in {"en", "ru", "ua", "es", "ca", "de", "fr", "it"}:
        return {"language": "none", "segments": [], "full_text": ""}

    raw_segments: list[dict[str, Any]] = []
    for item in raw.get("transcription", []):
        txt = str(item.get("text") or "").strip()
        if not txt:
            continue
        offsets = item.get("offsets", {})
        t0 = round(float(offsets.get("from", 0)) / 1000.0, 2)
        t1 = round(float(offsets.get("to", 0)) / 1000.0, 2)
        raw_segments.append({"start_s": t0, "end_s": t1, "text": txt})

    segments = _sanitize_whisper_segments(raw_segments)
    full_text = " ".join(s["text"] for s in segments).strip()
    return {
        "language": detected_lang if segments else "none",
        "segments": segments,
        "full_text": full_text,
    }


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
        if not _extract_16k_wav_for_whisper(ffmpeg_bin, video_path, wav_path):
            return {"language": "none", "segments": [], "full_text": ""}

        cmd = [
            whisper_bin,
            "-m",
            str(model_path),
            "-f",
            str(wav_path),
            "-l",
            language,
            "-mc",
            "64",
            "-oj",
            "-of",
            str(out_prefix),
            "-np",
        ]
        subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            preexec_fn=apply_background_media_qos if os.name == "posix" else None,
        )
        return _parse_whisper_json_output(Path(f"{out_prefix}.json"), fallback_lang=language)


def _device_mic_rank(source_device: str, filename: str = "") -> int:
    """Ranks microphone clarity for simultaneous multi-camera speech deduplication (higher = cleaner mic)."""
    dev = (source_device or "").lower()
    fn = (filename or "").upper()
    if "dji" in dev or fn.startswith("DJI_"):
        return 3  # Wireless DJI Mic Mini on chest/chin (`OsmoAudio` Stream `0:a:0`)
    if "iphone" in dev or fn.endswith(".MOV"):
        return 2  # iPhone 15 Pro directional beamforming / USB-C RX
    if "bleequp" in dev or fn.startswith("VIDEO_"):
        return 1  # BleeqUP Rover open-ear temple mic
    return 0


def _short_device_badge(source_device: str, filename: str = "") -> str:
    dev = (source_device or "").lower()
    fn = (filename or "").upper()
    if "dji" in dev or fn.startswith("DJI_"):
        return "DJI Action 5 + Mic Mini"
    if "iphone" in dev or fn.endswith(".MOV"):
        return "iPhone 15 Pro"
    if "bleequp" in dev or fn.startswith("VIDEO_"):
        return "BleeqUP Rover"
    return source_device or "Camera"


def _fmt_clock_mmss(sec: float) -> str:
    s = max(0.0, float(sec))
    mm = int(s // 60)
    rem = s - mm * 60
    return f"{mm:02d}:{rem:04.1f}"


def _fmt_signed_hhmmss(delta_s: float) -> str:
    sign = "+" if delta_s >= 0 else "-"
    total = int(round(abs(delta_s)))
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    if hh > 0:
        return f"{sign}{hh:02d}:{mm:02d}:{ss:02d}"
    return f"{sign}{mm:02d}:{ss:02d}"


def render_synchronized_project_transcript_md(
    project_dir: Path,
    *,
    transcripts: Optional[dict[str, Any]] = None,
    media_items: Optional[list[dict[str, Any]]] = None,
    gpx_points: Optional[list[dict[str, Any]]] = None,
    gpx_file_name: Optional[str] = None,
    studio_root: Optional[Path] = None,
) -> Path:
    """
    Renders a unified, time-synchronized, telemetry-tagged Markdown ride/shoot transcript (`transcript.md`)
    across all cameras (DJI + Mic Mini, BleeqUP Rover, iPhone) for immediate AI-coach feedback and `/storyboard` authoring.
    Saves to both `<project_dir>/transcript.md` and `04_Project_Catalog/<YEAR>/<project>/transcript.md`.
    """
    import bisect
    import datetime as dt
    import re
    from zoneinfo import ZoneInfo

    from agvs_core.ingest_sync import parse_media_utc

    root = (studio_root or get_studio_root()).expanduser().resolve()
    p_dir = project_dir.expanduser().resolve()

    if transcripts is None:
        tx_path = p_dir / ".proxies" / "offline_transcripts.json"
        transcripts = json.loads(tx_path.read_text(encoding="utf-8")) if tx_path.exists() else {}

    if media_items is None:
        mf_path = p_dir / "project_manifest.json"
        if mf_path.exists():
            mf_data = json.loads(mf_path.read_text(encoding="utf-8"))
            media_items = list(mf_data.get("media_inventory") or mf_data.get("media_items") or [])
            if not gpx_file_name:
                gpx_file_name = mf_data.get("gpx_file")
        else:
            media_items = []

    if gpx_points is None:
        primary_gpx, _ = select_primary_ride_gpx(p_dir, project_name=p_dir.name)
        if primary_gpx:
            gpx_points, _, _ = parse_gpx_with_summary(primary_gpx)
            if not gpx_file_name:
                gpx_file_name = primary_gpx.name
        else:
            gpx_points = []

    # Infer local timezone from GPX start coordinates (or fallback to America/Los_Angeles)
    tz_name = "America/Los_Angeles"
    if gpx_points:
        lat0, lon0 = float(gpx_points[0]["lat"]), float(gpx_points[0]["lon"])
        if 35.0 <= lat0 <= 45.0 and -10.0 <= lon0 <= 15.0:
            tz_name = "Europe/Madrid"
        elif 32.0 <= lat0 <= 42.0 and -125.0 <= lon0 <= -114.0:
            tz_name = "America/Los_Angeles"
    local_tz = ZoneInfo(tz_name)

    gpx_epochs = [float(p["time"].timestamp()) for p in gpx_points] if gpx_points else []
    ride_start_ep = gpx_epochs[0] if gpx_epochs else None
    ride_end_ep = gpx_epochs[-1] if gpx_epochs else None

    items_by_name: dict[str, dict[str, Any]] = {
        str(m.get("filename") or ""): m for m in (media_items or []) if m.get("filename")
    }

    # Build clip-grouped blocks (merging contiguous segments within <= 4.0s gap on the same clip)
    utterances: list[dict[str, Any]] = []
    per_clip_records: list[dict[str, Any]] = []

    all_clip_names = sorted(
        set(transcripts.keys()) | {str(m.get("filename")) for m in (media_items or []) if m.get("media_type") == "video"},
        key=lambda fn: (
            (parse_media_utc(items_by_name.get(fn) or {"filename": fn}, gpx_points) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)).timestamp(),
            fn,
        ),
    )

    for fname in all_clip_names:
        tx_entry = transcripts.get(fname)
        if not isinstance(tx_entry, dict):
            continue
        segs = _sanitize_whisper_segments(list(tx_entry.get("segments") or []))
        if not segs:
            continue
        item = items_by_name.get(fname) or {"filename": fname}
        clip_dt = parse_media_utc(item, gpx_points)
        if clip_dt is None and (p_dir / fname).exists():
            clip_dt = dt.datetime.fromtimestamp((p_dir / fname).stat().st_mtime, tz=dt.timezone.utc)
        if clip_dt is None:
            clip_dt = dt.datetime.now(dt.timezone.utc)

        dev = str(item.get("source_device") or "")
        lang = str(tx_entry.get("language") or "en")
        per_clip_records.append(
            {
                "filename": fname,
                "clip_dt": clip_dt,
                "device": _short_device_badge(dev, fname),
                "language": lang,
                "segments": segs,
            }
        )

        # Merge contiguous segments within <= 4.0s gap on the same clip into natural thoughts
        grouped: list[dict[str, Any]] = []
        for s in segs:
            s0 = float(s.get("start_s") or 0.0)
            s1 = max(s0 + 0.2, float(s.get("end_s") or (s0 + 1.0)))
            txt = str(s.get("text") or "").strip()
            if grouped and (s0 - grouped[-1]["end_s"]) <= 4.0 and (s1 - grouped[-1]["start_s"]) <= 45.0:
                grouped[-1]["end_s"] = round(s1, 2)
                grouped[-1]["text"] = f"{grouped[-1]['text']} {txt}".strip()
            else:
                grouped.append({"start_s": round(s0, 2), "end_s": round(s1, 2), "text": txt})

        for g in grouped:
            u_start_dt = clip_dt + dt.timedelta(seconds=g["start_s"])
            u_end_dt = clip_dt + dt.timedelta(seconds=g["end_s"])
            utterances.append(
                {
                    "filename": fname,
                    "source_device": dev,
                    "device_badge": _short_device_badge(dev, fname),
                    "mic_rank": _device_mic_rank(dev, fname),
                    "language": lang,
                    "start_s": g["start_s"],
                    "end_s": g["end_s"],
                    "utc_start": u_start_dt,
                    "utc_end": u_end_dt,
                    "ep_start": u_start_dt.timestamp(),
                    "ep_end": u_end_dt.timestamp(),
                    "text": g["text"],
                    "also_captured_on": [],
                }
            )

    utterances.sort(key=lambda u: (u["ep_start"], -u["mic_rank"], u["filename"]))

    # Deduplicate simultaneous multi-camera captures of the exact same spoken utterance
    merged_timeline: list[dict[str, Any]] = []
    for u in utterances:
        matched_primary: Optional[dict[str, Any]] = None
        for prev in reversed(merged_timeline[-6:]):
            if prev["filename"] == u["filename"] or prev["device_badge"] == u["device_badge"]:
                continue
            ov_start = max(prev["ep_start"], u["ep_start"])
            ov_end = min(prev["ep_end"], u["ep_end"])
            ov_dur = ov_end - ov_start
            min_dur = max(0.5, min(prev["ep_end"] - prev["ep_start"], u["ep_end"] - u["ep_start"]))
            mid_gap = abs(((prev["ep_start"] + prev["ep_end"]) * 0.5) - ((u["ep_start"] + u["ep_end"]) * 0.5))
            if (ov_dur / min_dur) >= 0.45 or mid_gap <= 2.5:
                matched_primary = prev
                break

        if matched_primary is None:
            merged_timeline.append(u)
            continue

        # Decide which camera has the cleaner/fuller capture
        u_better = (u["mic_rank"] > matched_primary["mic_rank"] and len(u["text"]) >= int(len(matched_primary["text"]) * 0.65)) or (
            len(u["text"]) > int(len(matched_primary["text"]) * 1.65)
        )
        if u_better:
            old_ref = f"`{matched_primary['filename']}` @ `{_fmt_clock_mmss(matched_primary['start_s'])}–{_fmt_clock_mmss(matched_primary['end_s'])}`"
            u["also_captured_on"] = list(matched_primary["also_captured_on"]) + [old_ref]
            idx_p = merged_timeline.index(matched_primary)
            merged_timeline[idx_p] = u
        else:
            alt_ref = f"`{u['filename']}` @ `{_fmt_clock_mmss(u['start_s'])}–{_fmt_clock_mmss(u['end_s'])}`"
            if alt_ref not in matched_primary["also_captured_on"]:
                matched_primary["also_captured_on"].append(alt_ref)

    def _telemetry_tag_for_epoch(ep_mid: float) -> str:
        if not gpx_points or not gpx_epochs or ride_start_ep is None or ride_end_ep is None:
            return ""
        if ep_mid < ride_start_ep - 45.0:
            return f"Pre-Ride `{_fmt_signed_hhmmss(ep_mid - ride_start_ep)}`"
        if ep_mid > ride_end_ep + 60.0:
            return f"Post-Ride `{_fmt_signed_hhmmss(ep_mid - ride_start_ep)}`"

        pos = bisect.bisect_left(gpx_epochs, ep_mid)
        cand_indices = [i for i in (pos - 1, pos) if 0 <= i < len(gpx_points)]
        pt = min((gpx_points[i] for i in cand_indices), key=lambda p: abs(float(p["time"].timestamp()) - ep_mid))
        elapsed_str = _fmt_signed_hhmmss(ep_mid - ride_start_ep)
        mi = float(pt.get("dist_mi") or (float(pt.get("dist_km") or 0.0) * 0.621371))
        km = float(pt.get("dist_km") or 0.0)
        mph = float(pt.get("spd_mph") if pt.get("spd_mph") is not None else (float(pt.get("speed_kmh") or 0.0) * 0.621371))
        grad = float(pt.get("gradient_pct") or 0.0)
        pwr = pt.get("power")
        hr = pt.get("hr")

        parts = [f"Ride `{elapsed_str}`", f"**mi {mi:.2f}** ({km:.1f} km)"]
        if mph < 1.5:
            parts.append("Stopped")
        else:
            parts.append(f"{mph:.1f} mph")
        if pwr is not None:
            parts.append(f"{int(round(float(pwr)))} W")
        if hr is not None:
            parts.append(f"{int(round(float(hr)))} bpm")
        if abs(grad) >= 0.5:
            parts.append(f"{grad:+.1f}%")
        return " · ".join(parts)

    total_video_clips = sum(1 for m in (media_items or []) if m.get("media_type") == "video") or len(transcripts)
    voiced_clips = len(per_clip_records)
    langs_seen = sorted({u["language"].upper() for u in merged_timeline if u.get("language")})

    md_lines = [
        f"# Synchronized Ride & Camera Transcript — `{p_dir.name}`",
        "",
        f"- **Folder:** `{p_dir}`",
        f"- **Timezone:** `{tz_name}`",
        f"- **Video Clips Scanned:** `{total_video_clips}` (`{voiced_clips}` clips with spoken audio, `{len(merged_timeline)}` chronological utterances)",
    ]
    if langs_seen:
        md_lines.append(f"- **Detected Languages:** `{', '.join(langs_seen)}`")
    if gpx_points and ride_start_ep is not None and ride_end_ep is not None:
        tot_km = float(gpx_points[-1].get("dist_km") or 0.0)
        tot_mi = tot_km * 0.621371
        start_loc = dt.datetime.fromtimestamp(ride_start_ep, tz=dt.timezone.utc).astimezone(local_tz).strftime("%Y-%m-%d %H:%M:%S %Z")
        end_loc = dt.datetime.fromtimestamp(ride_end_ep, tz=dt.timezone.utc).astimezone(local_tz).strftime("%H:%M:%S %Z")
        md_lines.append(
            f"- **Synchronized GPX Telemetry:** `{gpx_file_name or 'attached'}` · **{tot_mi:.1f} mi** ({tot_km:.1f} km) · `{start_loc}` → `{end_loc}`"
        )
    md_lines.extend(["", "---", "", "## 1. Chronological Unified Transcript (AI-Coach & Director Ready)", ""])

    if not merged_timeline:
        md_lines.append("_No spoken words detected across video clips in this folder._")
    else:
        for idx, u in enumerate(merged_timeline, start=1):
            loc_dt = u["utc_start"].astimezone(local_tz)
            wall_str = loc_dt.strftime("%H:%M:%S %Z")
            ep_mid = (u["ep_start"] + u["ep_end"]) * 0.5
            telem_str = _telemetry_tag_for_epoch(ep_mid)
            clip_span = f"`{u['filename']}` @ `{_fmt_clock_mmss(u['start_s'])}–{_fmt_clock_mmss(u['end_s'])}`"
            header_bits = [f"**#{idx:02d}** · `{wall_str}`"]
            if telem_str:
                header_bits.append(telem_str)
            header_bits.append(f"_{u['device_badge']}_ ({clip_span}, `{u['language'].upper()}`)")
            md_lines.append(f"### {' · '.join(header_bits)}")
            md_lines.append(f"> {u['text']}")
            if u["also_captured_on"]:
                md_lines.append(f"> *(Simultaneous angle: {', '.join(u['also_captured_on'])})*")
            md_lines.append("")

    md_lines.extend(["---", "", "## 2. Per-Clip Segment Index (Exact Clip Timecodes)", ""])
    if not per_clip_records:
        md_lines.append("_No speech segments._")
    else:
        for rec in per_clip_records:
            loc_clip = rec["clip_dt"].astimezone(local_tz).strftime("%H:%M:%S %Z")
            md_lines.append(f"### `{rec['filename']}` ({rec['device']} · Clip Start `{loc_clip}` · `{rec['language'].upper()}`)")
            for s in rec["segments"]:
                s0 = _fmt_clock_mmss(float(s.get("start_s") or 0.0))
                s1 = _fmt_clock_mmss(float(s.get("end_s") or 0.0))
                md_lines.append(f"- `[{s0} → {s1}]` {s.get('text', '').strip()}")
            md_lines.append("")

    rendered = "\n".join(md_lines).rstrip() + "\n"
    raw_out = p_dir / "transcript.md"
    raw_out.write_text(rendered, encoding="utf-8")

    year_m = re.match(r"^(20\d{2}|19\d{2})", p_dir.name)
    if year_m:
        cat_dir = root / "04_Project_Catalog" / year_m.group(1) / p_dir.name
        cat_dir.mkdir(parents=True, exist_ok=True)
        cat_out = cat_dir / "transcript.md"
        if cat_out.resolve() != raw_out.resolve():
            cat_out.write_text(rendered, encoding="utf-8")
    else:
        for cat_dir in (root / "04_Project_Catalog").glob(f"*/{p_dir.name}"):
            if cat_dir.is_dir() and (cat_dir / "transcript.md").resolve() != raw_out.resolve():
                (cat_dir / "transcript.md").write_text(rendered, encoding="utf-8")

    return raw_out


def transcribe_project_offline(
    project_dir: Path,
    force: bool = False,
    model_path: Path = DEFAULT_WHISPER_MODEL,
    studio_root: Optional[Path] = None,
    write_markdown: bool = True,
    media_items: Optional[list[dict[str, Any]]] = None,
    gpx_points: Optional[list[dict[str, Any]]] = None,
    gpx_file_name: Optional[str] = None,
    whisper_workers: Optional[int] = None,
) -> Path:
    """
    Transcribes all video clips in `project_dir` locally with Apple Silicon Metal `whisper-cli`
    (using 8-way parallel `ffmpeg` WAV extraction + batched single-model-load Metal workers),
    caches results in `<project_dir>/.proxies/offline_transcripts.json`, updates `project_manifest.json`,
    and exports synchronized `<project_dir>/transcript.md` (+ `04_Project_Catalog/YEAR/<project>/transcript.md`).
    """
    import concurrent.futures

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
            if p.is_file()
            and not p.name.startswith(".")
            and p.suffix.lower() in {".mp4", ".mov", ".m4v"}
            and not p.name.startswith(("bookend_intro_", "bookend_outro_"))
            and "_spotlight_4K" not in p.name
        ]
    )
    pending = [
        c
        for c in clips
        if force or c.name not in existing or "segments" not in existing.get(c.name, {})
    ]

    if pending:
        whisper_bin = shutil.which("whisper-cli") or find_binary("whisper-cli", required=False)
        ffmpeg_bin = find_binary("ffmpeg", required=False)
        if not whisper_bin or not ffmpeg_bin or not model_path.exists():
            # Fallback to per-clip helper (also handles unit-test monkeypatching cleanly)
            for clip in pending:
                print(f"  [Whisper M5 Offline] Transcribing {clip.name} ...")
                res = transcribe_clip_whisper_cpp(clip, model_path=model_path)
                existing[clip.name] = res
        elif len(pending) == 1:
            clip = pending[0]
            print(f"  [Whisper M5 Offline] Transcribing {clip.name} ...")
            res = transcribe_clip_whisper_cpp(clip, model_path=model_path)
            existing[clip.name] = res
            if res.get("full_text"):
                print(f"    -> [{res.get('language')}] {res['full_text'][:110]}")
        else:
            wav_workers = get_local_media_workers(len(pending))
            print(f"  [Whisper M5 Batch] Extracting 16 kHz audio across {len(pending)} clips ({wav_workers}-way Utility QoS)...")
            with tempfile.TemporaryDirectory(prefix="agvs_whisper_batch_") as tmpdir:
                tmp = Path(tmpdir)

                def _prep_one(idx_clip: tuple[int, Path]) -> tuple[Path, Optional[Path]]:
                    idx, clip_p = idx_clip
                    w_path = tmp / f"clip_{idx:04d}.wav"
                    ok = _extract_16k_wav_for_whisper(ffmpeg_bin, clip_p, w_path)
                    return clip_p, (w_path if ok else None)

                with concurrent.futures.ThreadPoolExecutor(max_workers=wav_workers) as ex:
                    prepped = list(ex.map(_prep_one, enumerate(pending)))

                voiced_pairs: list[tuple[Path, Path]] = []
                for clip_p, w_path in prepped:
                    if w_path is None:
                        existing[clip_p.name] = {"language": "none", "segments": [], "full_text": ""}
                    else:
                        voiced_pairs.append((clip_p, w_path))

                if voiced_pairs:
                    eff_gpu_w = whisper_workers if whisper_workers is not None else get_whisper_gpu_workers()
                    n_workers = max(1, min(int(eff_gpu_w), 2, len(voiced_pairs)))
                    w_threads = str(get_whisper_cpu_threads())
                    shards: list[list[tuple[Path, Path]]] = [voiced_pairs[i::n_workers] for i in range(n_workers)]
                    print(
                        f"  [Whisper M5 Batch] Running {n_workers} Metal GPU worker(s) (-t {w_threads}, Utility QoS) across "
                        f"{len(voiced_pairs)} active audio track(s)..."
                    )

                    def _run_shard(shard: list[tuple[Path, Path]]) -> None:
                        cmd = [
                            whisper_bin,
                            "-m",
                            str(model_path),
                            "-l",
                            "auto",
                            "-mc",
                            "64",
                            "-t",
                            w_threads,
                            "-oj",
                            "-np",
                            *[str(wp) for _, wp in shard],
                        ]
                        subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            check=False,
                            preexec_fn=apply_background_media_qos if os.name == "posix" else None,
                        )

                    with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as ex:
                        list(ex.map(_run_shard, shards))

                    for clip_p, w_path in voiced_pairs:
                        res = _parse_whisper_json_output(Path(f"{w_path}.json"), fallback_lang="auto")
                        existing[clip_p.name] = res
                        if res.get("full_text"):
                            print(f"    -> {clip_p.name} [{res.get('language')}]: {res['full_text'][:110]}")

    # Sanitize cached + new segments and prune deleted/renamed stale filenames from offline_transcripts.json
    live_names = {c.name for c in clips}
    if live_names:
        existing = {k: v for k, v in existing.items() if k in live_names}
    for v_entry in existing.values():
        if isinstance(v_entry, dict) and isinstance(v_entry.get("segments"), list):
            clean_s = _sanitize_whisper_segments(v_entry["segments"])
            v_entry["segments"] = clean_s
            v_entry["full_text"] = " ".join(s["text"] for s in clean_s).strip()
            if not clean_s:
                v_entry["language"] = "none"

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

    if write_markdown:
        md_path = render_synchronized_project_transcript_md(
            project_dir,
            transcripts=existing,
            media_items=media_items,
            gpx_points=gpx_points,
            gpx_file_name=gpx_file_name,
            studio_root=root,
        )
        print(f"  [Transcript Ready] Synchronized ride transcript written to: {md_path}")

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
