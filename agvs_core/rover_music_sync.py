"""
agvs_core/rover_music_sync.py
Diegetic Rover Open-Ear Music Matcher & Apple ShazamKit Sub-Frame Synchronizer.

Detects music bleeding from BleeqUP Rover open-ear speakers into on-ride `VIDEO_*.MP4` clips,
resolves the clean Hi-Fi studio track from `personal_music/` (local Mac iMusic library) or
fetches streamed tracks (e.g. Amazon Music shuffle) into `matched_ride_music/`, and uses
macOS native `ShazamKit` (`SHSignatureGenerator` + `SHCustomCatalog`) to phase-lock Track `A2`
(`bgm_in_s`) within ~10 ms (< 0.5 frame at 30 fps) of the live moment on the road.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import (
    find_binary,
    get_hot_media_dir,
    get_matched_ride_music_dir,
    get_studio_root,
    resolve_bgm_track_path,
)
from agvs_core.epidemic_sound import (
    EpidemicSoundMCPClient,
    collect_used_bgm_identifiers,
    match_content_id_global_block_artist,
)
from agvs_core.music_catalog import search_personal_music_library

TICKS_PER_SEC = 254_016_000_000

_SHAZAMKIT_SWIFT_SCRIPT = r"""
import Foundation
import AVFoundation
import ShazamKit

let args = CommandLine.arguments
guard args.count >= 3 else {
    fputs("Usage: shazamkit_match <reference_audio> <query_wav_1> [query_wav_2 ...]\n", stderr)
    exit(2)
}
let refPath = args[1]
let queryPaths = Array(args.dropFirst(2))

final class MatchDelegate: NSObject, SHSessionDelegate {
    var resultDict: [String: Any]? = nil
    var cont: CheckedContinuation<Void, Never>?

    func session(_ session: SHSession, didFind match: SHMatch) {
        if let item = match.mediaItems.first {
            resultDict = [
                "matched": true,
                "match_offset_s": item.matchOffset,
                "predicted_current_offset_s": item.predictedCurrentMatchOffset,
                "frequency_skew": item.frequencySkew
            ]
        }
        cont?.resume()
    }

    func session(_ session: SHSession, didNotFindMatchFor signature: SHSignature, error: Error?) {
        resultDict = [
            "matched": false,
            "error": error?.localizedDescription ?? ""
        ]
        cont?.resume()
    }
}

let delegate = MatchDelegate()
Task {
    do {
        let cat = SHCustomCatalog()
        let refUrl = URL(fileURLWithPath: refPath)
        let refSig = try await SHSignatureGenerator.signature(from: AVURLAsset(url: refUrl))
        try cat.addReferenceSignature(refSig, representing: [SHMediaItem(properties: [.title: refUrl.lastPathComponent])])

        var matchesOut: [[String: Any]] = []
        for qPath in queryPaths {
            let qUrl = URL(fileURLWithPath: qPath)
            let qSig = try await SHSignatureGenerator.signature(from: AVURLAsset(url: qUrl))
            if qSig.duration < cat.minimumQuerySignatureDuration || qSig.duration > cat.maximumQuerySignatureDuration {
                matchesOut.append(["query": qPath, "matched": false, "error": "query_duration_out_of_bounds"])
                continue
            }
            let session = SHSession(catalog: cat)
            session.delegate = delegate
            delegate.resultDict = nil
            await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
                delegate.cont = c
                session.match(qSig)
            }
            var entry = delegate.resultDict ?? ["matched": false]
            entry["query"] = qPath
            matchesOut.append(entry)
        }
        let payload: [String: Any] = [
            "song_duration_s": refSig.duration,
            "results": matchesOut
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        if let txt = String(data: data, encoding: .utf8) {
            print(txt)
        }
        exit(0)
    } catch {
        let errPayload: [String: Any] = ["error": error.localizedDescription]
        if let data = try? JSONSerialization.data(withJSONObject: errPayload),
           let txt = String(data: data, encoding: .utf8) {
            print(txt)
        }
        exit(1)
    }
}
RunLoop.main.run()
"""


def _probe_duration_s(media_path: Path) -> float:
    ffprobe = find_binary("ffprobe", required=False) or "ffprobe"
    res = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return max(0.0, float(res.stdout.strip()))
    except Exception:
        return 0.0


def is_wind_clipped_dji_backup_wav(path_or_name: Path | str) -> bool:
    """Return True for `DJI_*_D.WAV` (and any `DJI_*.WAV`) raw camera-body wind-clipped backup WAVs."""
    name = Path(str(path_or_name)).name
    return bool(re.match(r"(?i)^dji_.*\.wav$", name))


def is_outdoor_riding_clip(path_or_name: Path | str) -> bool:
    """Return True for outdoor riding video clips (`VIDEO_*.MP4` Rover or `DJI_*.MP4` Osmo Action)."""
    name = Path(str(path_or_name)).name
    low = name.lower()
    return low.startswith(("video_", "dji_")) and low.endswith((".mp4", ".mov", ".m4v"))


def _extract_query_slice_wav(
    media_path: Path,
    out_wav: Path,
    start_s: float,
    dur_s: float = 5.8,
    bandpass_wind: bool = False,
) -> bool:
    if is_wind_clipped_dji_backup_wav(media_path):
        return False
    ffmpeg = find_binary("ffmpeg", required=False) or "ffmpeg"
    map_args = (
        ["-map", "0:a:0"]
        if media_path.name.upper().startswith("DJI_") and media_path.suffix.lower() in (".mp4", ".mov", ".m4v")
        else []
    )
    af_args = ["-af", "highpass=f=240,lowpass=f=5500"] if bandpass_wind else []
    res = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-ss",
            f"{max(0.0, start_s):.3f}",
            "-t",
            f"{min(10.5, max(2.0, dur_s)):.3f}",
            "-i",
            str(media_path),
            *map_args,
            *af_args,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "44100",
            str(out_wav),
        ],
        capture_output=True,
        check=False,
    )
    return res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 4096


def _recognize_wav_via_shazamio(wav_paths: list[Path]) -> list[dict[str, Any]]:
    """Identifies unknown songs (including streamed Amazon Music / Spotify tracks) via `shazamio`."""
    py_code = (
        "import asyncio, json, sys\n"
        "from shazamio import Shazam\n"
        "async def run(paths):\n"
        "    s = Shazam()\n"
        "    out = []\n"
        "    for p in paths:\n"
        "        try:\n"
        "            r = await asyncio.wait_for(s.recognize(p), timeout=7.0)\n"
        "        except Exception:\n"
        "            r = {}\n"
        "        trk = r.get('track') or {}\n"
        "        m = (r.get('matches') or [{}])[0]\n"
        "        out.append({\n"
        "            'path': p,\n"
        "            'matched': bool(trk.get('title')),\n"
        "            'title': trk.get('title'),\n"
        "            'artist': trk.get('subtitle'),\n"
        "            'offset_s': m.get('offset'),\n"
        "        })\n"
        "        if trk.get('title'):\n"
        "            break\n"
        "    print(json.dumps(out))\n"
        "asyncio.run(run(sys.argv[1:]))\n"
    )
    uv_bin = find_binary("uv", required=False)
    str_paths = [str(p) for p in wav_paths]
    cmds: list[list[str]] = []
    if uv_bin:
        cmds.append([uv_bin, "run", "--no-project", "--python", "3.12", "--with", "shazamio", "python", "-c", py_code, *str_paths])
    cmds.append(["python3", "-c", py_code, *str_paths])

    for cmd in cmds:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
        except subprocess.TimeoutExpired:
            continue
        if res.returncode == 0 and res.stdout.strip():
            for line in reversed(res.stdout.strip().splitlines()):
                line = line.strip()
                if line.startswith("["):
                    try:
                        return json.loads(line)
                    except Exception:
                        continue
    return []


def identify_rover_clip_music(
    video_path: Path,
    candidate_offsets_s: Optional[list[float]] = None,
    window_dur_s: float = 5.8,
    bandpass_wind: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    """
    Scans 1–3 short audio slices of an on-ride (`VIDEO_*.MP4`, `DJI_*.MP4`) or venue (`IMG_*.MOV`) clip
    to detect any diegetic music playing during recording.
    Automatically excludes `DJI_*_D.WAV` backup files and defaults `bandpass_wind=True`
    (`highpass=f=240,lowpass=f=5500`) on outdoor riding clips (`VIDEO_*.MP4`, `DJI_*.MP4`).
    """
    if is_wind_clipped_dji_backup_wav(video_path):
        return None
    dur_s = _probe_duration_s(video_path)
    if dur_s < 2.5:
        return None

    eff_bandpass = is_outdoor_riding_clip(video_path) if bandpass_wind is None else bool(bandpass_wind)

    offsets: list[float] = []
    for off in (candidate_offsets_s or [0.0, 5.0]):
        if 0.0 <= off <= max(0.0, dur_s - 2.5) and all(abs(off - existing) >= 1.5 for existing in offsets):
            offsets.append(round(off, 3))
    if not offsets:
        offsets = [0.0]

    with tempfile.TemporaryDirectory(prefix="agvs_rover_id_") as tmp_s:
        tmp_dir = Path(tmp_s)
        slice_specs: list[tuple[float, Path]] = []
        for idx, off in enumerate(offsets):
            w_path = tmp_dir / f"slice_{idx}.wav"
            if _extract_query_slice_wav(
                video_path,
                w_path,
                start_s=off,
                dur_s=min(window_dur_s, dur_s - off),
                bandpass_wind=eff_bandpass,
            ):
                slice_specs.append((off, w_path))

        if not slice_specs:
            return None

        recognized = _recognize_wav_via_shazamio([p for _, p in slice_specs])
        off_by_path = {str(p): off for off, p in slice_specs}
        for rec in recognized:
            if rec.get("matched") and rec.get("title"):
                win_off = off_by_path.get(rec["path"], 0.0)
                rough_off = float(rec.get("offset_s") or 0.0)
                return {
                    "title": str(rec["title"]).strip(),
                    "artist": str(rec.get("artist") or "").strip(),
                    "matched_window_start_s": win_off,
                    "rough_song_offset_at_clip_zero_s": round(max(0.0, rough_off - win_off), 3),
                }
    return None


def _safe_slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text.strip())
    return cleaned.strip("_") or "Unknown"


def _substitute_via_epidemic_sound(
    artist: str,
    clean_title: str,
    *,
    reason: str,
    studio_root: Optional[Path] = None,
    allow_download: bool = True,
    exclude_project: Optional[str] = None,
    epidemic_client: Any = None,
) -> Optional[str]:
    query = f"{artist} {clean_title}".strip()
    print(f"  [BGM-INTERCEPT] '{artist} - {clean_title}' intercepted ({reason}); querying Epidemic Sound for acoustic match...")
    client = epidemic_client or EpidemicSoundMCPClient()
    _ref, tracks = client.search_similar_to_external_song(query, exclude_project=exclude_project)
    if not tracks:
        return None

    best = tracks[0]
    if isinstance(best.get("path"), str) and best["path"].strip():
        return best["path"].strip()

    eff_root = Path(studio_root) if studio_root is not None else get_studio_root()
    cat_p = eff_root / "03_Audio_Library" / "01_Curated_BGM" / "music_catalog.json"
    if cat_p.exists() and best.get("id"):
        try:
            cat_data = json.loads(cat_p.read_text(encoding="utf-8"))
            for row in cat_data.get("tracks") or []:
                if str(row.get("epidemic_id") or "") == str(best["id"]) and row.get("path"):
                    cand_disk = eff_root / str(row["path"])
                    if cand_disk.exists():
                        return str(row["path"])
        except Exception:
            pass

    if not allow_download or not best.get("id"):
        return None

    dl_entry = client.download_recording(
        str(best["id"]),
        category="03_Punchy_Climbs",
        metadata_hint=best,
        notes=f"Acoustically matched replacement ({reason}) for {artist} - {clean_title}",
    )
    return str(dl_entry.get("path")) if dl_entry.get("path") else None


def resolve_or_fetch_matched_bgm(
    title: str,
    artist: str,
    studio_root: Optional[Path] = None,
    allow_download: bool = True,
    exclude_project: Optional[str] = None,
    epidemic_client: Any = None,
) -> Optional[str]:
    """
    1. Intercepts ONLY if `(artist, title)` matches `CONTENT_ID_GLOBAL_BLOCK_ARTISTS` OR was already
       used in a prior project (`collect_used_bgm_identifiers()`), substituting an acoustically matched
       Epidemic Sound track via `EpidemicSoundMCPClient().search_similar_to_external_song(...)`.
    2. For allowed commercial tracks (e.g. Deep Purple), resolves clean studio audio from `personal_music/`
       (or `matched_ride_music/` via `yt-dlp`) and prints a 1-line post-upload reminder to verify
       `"No impact"` on visibility while `unlisted`.
    """
    clean_title = re.sub(r"\s*\([^)]*\)\s*", " ", title).strip() or title.strip()
    blocked_artist = match_content_id_global_block_artist(artist) or match_content_id_global_block_artist(
        f"{artist} {clean_title}"
    )
    if blocked_artist:
        return _substitute_via_epidemic_sound(
            artist,
            clean_title,
            reason=f"Content ID Global-Block artist '{blocked_artist}'",
            studio_root=studio_root,
            allow_download=allow_download,
            exclude_project=exclude_project,
            epidemic_client=epidemic_client,
        )

    art_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]+", artist) if len(t) >= 3]
    candidate_rel: Optional[str] = None

    direct_hits = search_personal_music_library(
        query=clean_title,
        artist=artist,
        exclude_used=False,
        limit=10,
        studio_root=studio_root,
    )
    if direct_hits:
        candidate_rel = direct_hits[0]["path"]
    else:
        broad_hits = search_personal_music_library(
            query=clean_title,
            artist="",
            exclude_used=False,
            limit=25,
            studio_root=studio_root,
        )
        for h in broad_hits:
            hay = f"{h['artist']} {h['album']} {h['filename']}".lower()
            if not art_tokens or any(tok in hay for tok in art_tokens):
                candidate_rel = h["path"]
                break

    used_ids = collect_used_bgm_identifiers(exclude_project=exclude_project, studio_root=studio_root)
    slug_name = f"{_safe_slug(artist)}_-_{_safe_slug(clean_title)}"
    art_alnum = re.sub(r"[^a-z0-9]", "", artist.lower())
    title_alnum = re.sub(r"[^a-z0-9]", "", clean_title.lower())
    check_keys = {
        f"{slug_name}.mp3".lower(),
        slug_name.lower(),
    }
    if art_alnum and title_alnum:
        check_keys.add(f"{art_alnum}::{title_alnum}")
    if candidate_rel:
        p_cand = Path(candidate_rel)
        check_keys.add(p_cand.name.lower())
        check_keys.add(p_cand.stem.lower())

    if used_ids.intersection(check_keys):
        return _substitute_via_epidemic_sound(
            artist,
            clean_title,
            reason="already used in a prior project",
            studio_root=studio_root,
            allow_download=allow_download,
            exclude_project=exclude_project,
            epidemic_client=epidemic_client,
        )

    resolved_rel: Optional[str] = candidate_rel
    if not resolved_rel:
        if not allow_download:
            return None
        out_dir = get_matched_ride_music_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        target_mp3 = out_dir / f"{slug_name}.mp3"
        if not target_mp3.exists():
            yt_dlp = find_binary("yt-dlp", required=True)
            out_tmpl = str(out_dir / f"{slug_name}.%(ext)s")
            query = f"ytsearch1:{artist} - {clean_title} Official Audio"
            subprocess.run(
                [
                    yt_dlp,
                    "-x",
                    "--audio-format",
                    "mp3",
                    "--audio-quality",
                    "0",
                    "-o",
                    out_tmpl,
                    query,
                ],
                check=True,
                capture_output=True,
            )
        if target_mp3.exists():
            resolved_rel = f"matched_ride_music/{target_mp3.name}"

    if resolved_rel:
        print(
            f'  [BGM-REMINDER] Commercial track "{artist} - {clean_title}" preserved: '
            'post-upload, verify Content ID shows "No impact" on visibility while `unlisted`.'
        )
    return resolved_rel


def compute_shazamkit_exact_offset(
    media_path: Path,
    studio_track_path: Path,
    sample_offsets_s: Optional[list[float]] = None,
    window_dur_s: float = 5.8,
    bandpass_wind: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    """
    Uses macOS native `ShazamKit` (`SHSignatureGenerator` + `SHCustomCatalog`) to lock the
    sub-frame (~10 ms) offset of `studio_track_path` at `t = 0.0s` of `media_path`.
    """
    if is_wind_clipped_dji_backup_wav(media_path):
        return None
    swift_bin = find_binary("swift", required=False) or "swift"
    clip_dur = _probe_duration_s(media_path)
    if clip_dur < 2.0 or not studio_track_path.exists():
        return None

    eff_bandpass = is_outdoor_riding_clip(media_path) if bandpass_wind is None else bool(bandpass_wind)
    offsets = [
        round(off, 3)
        for off in (sample_offsets_s or [0.0, 5.0])
        if 0.0 <= off <= max(0.0, clip_dur - 2.2)
    ]
    if not offsets:
        offsets = [0.0]

    with tempfile.TemporaryDirectory(prefix="agvs_shazamkit_") as tmp_s:
        tmp_dir = Path(tmp_s)
        q_files: list[tuple[float, Path]] = []
        for idx, off in enumerate(offsets):
            qp = tmp_dir / f"q_{idx}.wav"
            if _extract_query_slice_wav(
                media_path,
                qp,
                start_s=off,
                dur_s=min(window_dur_s, clip_dur - off),
                bandpass_wind=eff_bandpass,
            ):
                q_files.append((off, qp))
        if not q_files:
            return None

        res = subprocess.run(
            [swift_bin, "-e", _SHAZAMKIT_SWIFT_SCRIPT, str(studio_track_path), *[str(p) for _, p in q_files]],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None

        payload = json.loads(res.stdout.strip().splitlines()[-1])
        song_dur_s = float(payload.get("song_duration_s") or _probe_duration_s(studio_track_path))
        off_by_q = {str(p): off for off, p in q_files}

        zero_estimates: list[float] = []
        freq_skews: list[float] = []
        for item in payload.get("results") or []:
            if item.get("matched") and item.get("match_offset_s") is not None:
                q_off = off_by_q.get(item.get("query", ""), 0.0)
                zero_estimates.append(float(item["match_offset_s"]) - q_off)
                freq_skews.append(float(item.get("frequency_skew") or 0.0))

        if not zero_estimates:
            return None

        mean_zero_s = sum(zero_estimates) / len(zero_estimates)
        spread_ms = (max(zero_estimates) - min(zero_estimates)) * 1000.0 if len(zero_estimates) > 1 else 0.0
        return {
            "song_offset_at_clip_zero_s": round(mean_zero_s, 3),
            "song_duration_s": round(song_dur_s, 3),
            "window_count": len(zero_estimates),
            "spread_ms": round(spread_ms, 2),
            "frequency_skew": round(sum(freq_skews) / len(freq_skews), 6),
        }


def compute_timeline_bgm_sync_plan(
    bgm_relpath: str,
    timeline_cut_start_s: float,
    cut_src_in_s: float,
    song_offset_at_clip_zero_s: float,
    song_duration_s: float,
    timeline_total_dur_s: float,
    fallback_intro_bgm: Optional[str] = None,
    phase2_handoff_s: Optional[float] = None,
    phase1_bgm_in_s: float = 0.0,
) -> dict[str, Any]:
    """
    Computes the declarative `bgm_track` / `bgm_in_s` / `bgm_tracks` configuration so Track `A2`
    arrives at `song_offset_at_clip_zero_s + cut_src_in_s` at exact timeline second `timeline_cut_start_s`.
    Supports an explicit 2-phase chapter handoff (`phase2_handoff_s` + `fallback_intro_bgm`).
    """
    song_pos_at_cut_s = float(song_offset_at_clip_zero_s) + float(cut_src_in_s)
    lead_in_needed_s = float(timeline_cut_start_s)

    if (
        phase2_handoff_s is not None
        and fallback_intro_bgm
        and 6.0 <= float(phase2_handoff_s) < lead_in_needed_s
        and song_pos_at_cut_s >= (lead_in_needed_s - float(phase2_handoff_s))
    ):
        xfade_half_s = 0.9
        p2_start = round(max(0.0, float(phase2_handoff_s) - xfade_half_s), 3)
        p1_end = round(min(float(timeline_total_dur_s), float(phase2_handoff_s) + xfade_half_s), 3)
        p2_bgm_in = round(song_pos_at_cut_s - (lead_in_needed_s - p2_start), 3)
        return {
            "mode": "two_phase_chapter_lock",
            "bgm_track": fallback_intro_bgm,
            "bgm_in_s": round(float(phase1_bgm_in_s), 3),
            "bgm_tracks": [
                {
                    "file": fallback_intro_bgm,
                    "start_s": 0.0,
                    "end_s": p1_end,
                    "bgm_in_s": round(float(phase1_bgm_in_s), 3),
                },
                {
                    "file": bgm_relpath,
                    "start_s": p2_start,
                    "end_s": round(float(timeline_total_dur_s), 3),
                    "bgm_in_s": p2_bgm_in,
                },
            ],
            "song_pos_at_cut_s": round(song_pos_at_cut_s, 3),
            "timeline_cut_start_s": round(lead_in_needed_s, 3),
            "wraps_end_of_song": (p2_bgm_in + (float(timeline_total_dur_s) - p2_start)) > float(song_duration_s),
        }

    if song_pos_at_cut_s >= lead_in_needed_s:
        bgm_in_s = round(song_pos_at_cut_s - lead_in_needed_s, 3)
        return {
            "mode": "single_continuous_lock",
            "bgm_track": bgm_relpath,
            "bgm_in_s": bgm_in_s,
            "bgm_tracks": [
                {
                    "file": bgm_relpath,
                    "start_s": 0.0,
                    "end_s": round(float(timeline_total_dur_s), 3),
                    "bgm_in_s": bgm_in_s,
                }
            ],
            "song_pos_at_cut_s": round(song_pos_at_cut_s, 3),
            "timeline_cut_start_s": round(lead_in_needed_s, 3),
            "wraps_end_of_song": (bgm_in_s + float(timeline_total_dur_s)) > float(song_duration_s),
        }

    phase2_start_s = round(lead_in_needed_s - song_pos_at_cut_s, 3)
    if fallback_intro_bgm and phase2_start_s >= 6.0:
        return {
            "mode": "two_phase_crossfade_lock",
            "bgm_track": fallback_intro_bgm,
            "bgm_in_s": 0.0,
            "bgm_tracks": [
                {
                    "file": fallback_intro_bgm,
                    "start_s": 0.0,
                    "end_s": round(min(float(timeline_total_dur_s), phase2_start_s + 1.5), 3),
                    "bgm_in_s": 0.0,
                },
                {
                    "file": bgm_relpath,
                    "start_s": phase2_start_s,
                    "end_s": round(float(timeline_total_dur_s), 3),
                    "bgm_in_s": 0.0,
                },
            ],
            "song_pos_at_cut_s": round(song_pos_at_cut_s, 3),
            "timeline_cut_start_s": round(lead_in_needed_s, 3),
            "wraps_end_of_song": False,
        }

    wrapped_in_s = round((song_pos_at_cut_s - lead_in_needed_s) % max(1.0, float(song_duration_s)), 3)
    return {
        "mode": "wrapped_loop_lock",
        "bgm_track": bgm_relpath,
        "bgm_in_s": wrapped_in_s,
        "bgm_tracks": [
            {
                "file": bgm_relpath,
                "start_s": 0.0,
                "end_s": round(float(timeline_total_dur_s), 3),
                "bgm_in_s": wrapped_in_s,
            }
        ],
        "song_pos_at_cut_s": round(song_pos_at_cut_s, 3),
        "timeline_cut_start_s": round(lead_in_needed_s, 3),
        "wraps_end_of_song": True,
    }


def compute_scene_interject_bgm_plan(
    matched_bgm_relpath: str,
    scene_start_s: float,
    scene_end_s: float,
    anchor_cut_timeline_start_s: float,
    anchor_cut_src_in_s: float,
    song_offset_at_clip_zero_s: float,
    timeline_total_dur_s: float,
    surrounding_bgm_relpath: Optional[str] = None,
    xfade_half_s: float = 0.9,
) -> dict[str, Any]:
    """
    Interjects clean Hi-Fi studio music specifically across a live venue / bar / party / street
    scene (`[scene_start_s, scene_end_s]`, shot on iPhone, DJI, or Rover) while keeping optional
    surrounding soundtrack cues before and/or after the scene, sub-frame locked (`±10 ms`) to
    the live performance or PA music at `anchor_cut_timeline_start_s`.
    """
    song_pos_at_anchor_s = float(song_offset_at_clip_zero_s) + float(anchor_cut_src_in_s)
    eff_start = round(max(0.0, float(scene_start_s) - (xfade_half_s if surrounding_bgm_relpath and scene_start_s > 2.0 else 0.0)), 3)
    eff_end = round(
        min(
            float(timeline_total_dur_s),
            float(scene_end_s) + (xfade_half_s if surrounding_bgm_relpath and scene_end_s < timeline_total_dur_s - 2.0 else 0.0),
        ),
        3,
    )
    interject_bgm_in_s = round(max(0.0, song_pos_at_anchor_s - (float(anchor_cut_timeline_start_s) - eff_start)), 3)

    phases: list[dict[str, Any]] = []
    if surrounding_bgm_relpath and float(scene_start_s) >= 4.0:
        phases.append(
            {
                "file": surrounding_bgm_relpath,
                "start_s": 0.0,
                "end_s": round(min(float(timeline_total_dur_s), float(scene_start_s) + xfade_half_s), 3),
                "bgm_in_s": 0.0,
            }
        )

    phases.append(
        {
            "file": matched_bgm_relpath,
            "start_s": eff_start,
            "end_s": eff_end,
            "bgm_in_s": interject_bgm_in_s,
        }
    )

    if surrounding_bgm_relpath and (float(timeline_total_dur_s) - float(scene_end_s)) >= 6.0:
        tail_start = round(max(0.0, float(scene_end_s) - xfade_half_s), 3)
        phases.append(
            {
                "file": surrounding_bgm_relpath,
                "start_s": tail_start,
                "end_s": round(float(timeline_total_dur_s), 3),
                "bgm_in_s": tail_start,
            }
        )

    first_phase = phases[0]
    return {
        "mode": "scene_interject_lock",
        "bgm_track": first_phase["file"],
        "bgm_in_s": first_phase["bgm_in_s"],
        "bgm_tracks": phases,
        "song_pos_at_cut_s": round(song_pos_at_anchor_s, 3),
        "timeline_cut_start_s": round(float(anchor_cut_timeline_start_s), 3),
        "scene_window_s": [round(float(scene_start_s), 3), round(float(scene_end_s), 3)],
        "wraps_end_of_song": False,
    }


def _resolve_raw_dir_for_project(proj_dir: Path) -> Path:
    year = proj_dir.parent.name
    candidate = get_hot_media_dir() / year / proj_dir.name
    if candidate.exists():
        return candidate
    manifest_p = proj_dir / "project_manifest.json"
    if manifest_p.exists():
        data = json.loads(manifest_p.read_text(encoding="utf-8"))
        rel = data.get("media_folder_relpath") or data.get("project_folder")
        if rel and not Path(str(rel)).is_absolute():
            alt = get_hot_media_dir() / str(rel)
            if alt.exists():
                return alt
    return candidate


def _lookup_cut_timeline_starts(proj_dir: Path, cuts: list[dict[str, Any]]) -> tuple[dict[int, float], float]:
    """Reads exact post-transition tick timestamps from `<project>.fcproj` when available."""
    fcproj_p = proj_dir / f"{proj_dir.name}.fcproj"
    starts: dict[int, float] = {}
    if fcproj_p.exists():
        try:
            doc = json.loads(fcproj_p.read_text(encoding="utf-8"))
            seq_id = str(doc.get("view", {}).get("active_sequence") or 98)
            seq = doc.get("project", {}).get("items", {}).get(seq_id, {}).get("kind", {}).get("Sequence", {})
            v1_items = (seq.get("video_tracks") or [{}])[0].get("items") or []
            if len(v1_items) == len(cuts):
                max_end = 0.0
                for cut, it in zip(cuts, v1_items):
                    st = float(it.get("start", 0)) / TICKS_PER_SEC
                    dur = float(it.get("duration", 0)) / TICKS_PER_SEC
                    starts[int(cut["cut_num"])] = st
                    max_end = max(max_end, st + dur)
                return starts, round(max_end, 3)
        except Exception:
            pass

    cur = 0.0
    for cut in cuts:
        starts[int(cut["cut_num"])] = round(cur, 3)
        cur += float(cut.get("dur", 0.0))
    return starts, round(cur, 3)


def _is_eligible_video_cut(
    cut: dict[str, Any],
    target_cut_nums: Optional[set[int]],
    scan_all_cameras: bool = True,
) -> bool:
    if cut.get("is_still"):
        return False
    src_name = str(cut.get("source") or "")
    low = src_name.lower()
    if is_wind_clipped_dji_backup_wav(src_name) or low.endswith(".wav"):
        return False
    if low.startswith("bookend_") or not low.endswith((".mp4", ".mov", ".m4v")):
        return False
    if target_cut_nums is not None:
        return int(cut["cut_num"]) in target_cut_nums
    if scan_all_cameras:
        # Always check ALL camera video sources by default:
        #   - BleeqUP Rover (`VIDEO_*.MP4`) open-ear speakers
        #   - DJI Osmo Action 5 Pro (`DJI_*.MP4` Stream #0:1 wireless Mic Mini hooked under chin,
        #     which hears Rover speakers clearly even when Rover isn't recording; never use `.WAV`)
        #   - iPhone (`IMG_*.MOV` / `A001_*.MOV`) party, bar, café, concert, or street music scenes
        return True
    return src_name.upper().startswith(("VIDEO_", "DJI_"))


def sync_project_rover_music(
    proj_dir: Path,
    apply: bool = False,
    allow_download: bool = True,
    all_cameras: bool = True,
    target_cut_nums: Optional[set[int]] = None,
    phase1_bgm: Optional[str] = None,
    phase1_bgm_in_s: float = 0.0,
    phase2_handoff_s: Optional[float] = None,
    scene_window_s: Optional[tuple[float, float]] = None,
) -> dict[str, Any]:
    """
    Universal Diegetic Scene Music Matcher & Sub-Frame Synchronizer (BleeqUP Rover `VIDEO_*.MP4`,
    iPhone `IMG_*.MOV`/`.MP4` bar/venue/party scenes, DJI `DJI_*.MP4`, etc.).
    """
    proj_dir = proj_dir.expanduser().resolve()
    spec_p = proj_dir / "timeline_spec.json"
    if not spec_p.exists():
        raise FileNotFoundError(f"timeline_spec.json not found in {proj_dir}")

    spec = json.loads(spec_p.read_text(encoding="utf-8"))
    cuts = spec.get("cuts") or []
    raw_dir = _resolve_raw_dir_for_project(proj_dir)
    cut_starts, total_dur_s = _lookup_cut_timeline_starts(proj_dir, cuts)

    eff_all_cameras = bool(all_cameras)

    detections: list[dict[str, Any]] = []
    for cut in cuts:
        if not _is_eligible_video_cut(cut, target_cut_nums=target_cut_nums, scan_all_cameras=eff_all_cameras):
            continue
        src_name = str(cut.get("source") or "")
        clip_path = raw_dir / src_name
        if not clip_path.exists():
            continue

        cut_num = int(cut["cut_num"])
        cut_src_in = float(cut.get("src_in", 0.0) or 0.0)
        cand_offsets = [0.0, cut_src_in, max(0.0, cut_src_in - 3.0), 5.0]
        id_info = identify_rover_clip_music(clip_path, candidate_offsets_s=cand_offsets)
        if not id_info:
            continue

        bgm_rel = resolve_or_fetch_matched_bgm(
            title=id_info["title"],
            artist=id_info["artist"],
            studio_root=get_studio_root(),
            allow_download=allow_download,
            exclude_project=proj_dir.name,
        )
        if not bgm_rel:
            continue

        studio_track_p = resolve_bgm_track_path(bgm_rel, studio_root=get_studio_root())
        is_es_substitute = "01_curated_bgm" in bgm_rel.lower() or "_es_" in bgm_rel.lower()
        sk_info = (
            None
            if is_es_substitute
            else compute_shazamkit_exact_offset(
                media_path=clip_path,
                studio_track_path=studio_track_p,
                sample_offsets_s=[0.0, 5.0, cut_src_in],
            )
        )
        if is_es_substitute:
            zero_off_s = 0.0
            song_dur_s = _probe_duration_s(studio_track_p)
            sync_engine = "epidemic_sound_acoustic_substitute"
            spread_ms = None
        elif sk_info:
            zero_off_s = sk_info["song_offset_at_clip_zero_s"]
            song_dur_s = sk_info["song_duration_s"]
            sync_engine = "apple_shazamkit_subframe"
            spread_ms = sk_info["spread_ms"]
        else:
            zero_off_s = id_info["rough_song_offset_at_clip_zero_s"]
            song_dur_s = _probe_duration_s(studio_track_p)
            sync_engine = "shazamio_coarse"
            spread_ms = None

        intro_bgm = phase1_bgm or spec.get("bgm_track")
        if scene_window_s is not None:
            plan = compute_scene_interject_bgm_plan(
                matched_bgm_relpath=bgm_rel,
                scene_start_s=scene_window_s[0],
                scene_end_s=scene_window_s[1],
                anchor_cut_timeline_start_s=cut_starts[cut_num],
                anchor_cut_src_in_s=cut_src_in,
                song_offset_at_clip_zero_s=zero_off_s,
                timeline_total_dur_s=total_dur_s,
                surrounding_bgm_relpath=intro_bgm if intro_bgm != bgm_rel else None,
            )
        else:
            plan = compute_timeline_bgm_sync_plan(
                bgm_relpath=bgm_rel,
                timeline_cut_start_s=cut_starts[cut_num],
                cut_src_in_s=cut_src_in,
                song_offset_at_clip_zero_s=zero_off_s,
                song_duration_s=song_dur_s,
                timeline_total_dur_s=total_dur_s,
                fallback_intro_bgm=intro_bgm,
                phase2_handoff_s=phase2_handoff_s,
                phase1_bgm_in_s=phase1_bgm_in_s,
            )
        detections.append(
            {
                "cut_num": cut_num,
                "source_clip": src_name,
                "cut_src_in_s": cut_src_in,
                "timeline_cut_start_s": cut_starts[cut_num],
                "title": id_info["title"],
                "artist": id_info["artist"],
                "resolved_bgm_relpath": bgm_rel,
                "sync_engine": sync_engine,
                "window_spread_ms": spread_ms,
                "song_offset_at_clip_zero_s": zero_off_s,
                "song_duration_s": song_dur_s,
                "plan": plan,
            }
        )

    applied = False
    if apply and detections:
        chosen = detections[-1]
        plan = chosen["plan"]
        spec["bgm_track"] = plan["bgm_track"]
        spec["bgm_in_s"] = plan["bgm_in_s"]
        spec["bgm_tracks"] = plan["bgm_tracks"]
        spec["diegetic_music_sync"] = {
            "anchored_cut_num": chosen["cut_num"],
            "source_clip": chosen["source_clip"],
            "title": chosen["title"],
            "artist": chosen["artist"],
            "mode": plan["mode"],
            "sync_engine": chosen["sync_engine"],
            "song_pos_at_cut_s": plan["song_pos_at_cut_s"],
            "timeline_cut_start_s": plan["timeline_cut_start_s"],
            "window_spread_ms": chosen["window_spread_ms"],
        }
        spec_p.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        applied = True

    return {
        "project_name": proj_dir.name,
        "total_dur_s": total_dur_s,
        "detections": detections,
        "applied": applied,
    }


sync_project_diegetic_music = sync_project_rover_music


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        description="Universal Diegetic Music Matcher & Sub-Frame ShazamKit Synchronizer (Rover, iPhone bar/venue clips, DJI)"
    )
    p.add_argument("--project-dir", required=True, help="Path to 04_Project_Catalog/YEAR/<project>")
    p.add_argument("--apply", action="store_true", help="Write synced bgm_track / bgm_tracks into timeline_spec.json")
    p.add_argument("--all-cameras", action="store_true", default=True, help="Scan all camera video cuts by default (Rover .MP4, DJI .MP4 chin Mic Mini, iPhone .MOV party/venue clips)")
    p.add_argument("--rover-only", action="store_true", help="Restrict scan strictly to BleeqUP Rover VIDEO_*.MP4 cuts")
    p.add_argument("--cut-nums", default="", help="Comma-separated cut_num list to scan (e.g. '15' or '6,7,8' for a bar scene)")
    p.add_argument("--phase1-bgm", default="", help="Optional Phase 1 BGM relpath before handing off to the synced diegetic track")
    p.add_argument("--phase1-in-s", type=float, default=0.0, help="Start offset (bgm_in_s) into --phase1-bgm")
    p.add_argument("--handoff-s", type=float, default=None, help="Timeline second to crossfade from --phase1-bgm into the synced track")
    p.add_argument("--scene-window", default="", help="Interject matched song only across 'start_s,end_s' (e.g. '42.0,86.5' for a bar scene)")
    p.add_argument("--no-download", action="store_true", help="Only match local personal_music/ without yt-dlp fallback")
    args = p.parse_args(argv)

    cut_nums_set = {int(x.strip()) for x in args.cut_nums.split(",") if x.strip().isdigit()} or None
    scene_win: Optional[tuple[float, float]] = None
    if args.scene_window and "," in args.scene_window:
        s_a, s_b = args.scene_window.split(",", 1)
        scene_win = (float(s_a.strip()), float(s_b.strip()))

    report = sync_project_rover_music(
        proj_dir=Path(args.project_dir),
        apply=args.apply,
        allow_download=not args.no_download,
        all_cameras=False if args.rover_only else args.all_cameras,
        target_cut_nums=cut_nums_set,
        phase1_bgm=args.phase1_bgm.strip() or None,
        phase1_bgm_in_s=args.phase1_in_s,
        phase2_handoff_s=args.handoff_s,
        scene_window_s=scene_win,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
