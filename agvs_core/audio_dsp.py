"""Broadcast 4-track audio DSP: 180Hz midrange BGM calibration, keyframed ducking, single-pass Studio-Dry VO, and SFX peak alignment."""

from __future__ import annotations

import array as _array
import datetime as _dt
import json
import math
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

from agvs_core.config import find_binary, get_studio_root, resolve_project_scratch_file

DEFAULT_BGM_RIDING_DB = -17.2
MAX_BGM_RIDING_LUFS = -15.5
DEFAULT_BGM_DUCK_DB = 11.5
MAX_BGM_DUCKED_LUFS = -27.5
BGM_DUCK_RAMP_S = 0.35
BGM_SPEECH_MERGE_GAP_S = 2.5

A1_BOUNDARY_FADE_S = 0.35
OUTDOOR_WIND_SPEED_MPH_THRESHOLD = 8.5
DUAL_MIC_SOLO_ASYMMETRY_DB = 7.5
DUAL_MIC_SPLIT_STEREO_ASYMMETRY_DB = 1.4
OUTDOOR_WIND_HPF_FILTER = "highpass=f=240:poles=2,highpass=f=240:poles=2"
OUTDOOR_WIND_CORE_CLEANUP = "equalizer=f=340:t=q:w=1.0:g=-3.0,lowpass=f=6200,afftdn=nr=20:nf=-30:tn=1"
OUTDOOR_WIND_INTER_WORD_ATTEN_DB = 12.0
OUTDOOR_WIND_PRE_WORD_ATTACK_S = 0.25
OUTDOOR_WIND_POST_WORD_DECAY_S = 0.45
WHISPER_STEM_WORDS_CACHE_FILENAME = ".whisper_stem_words_v2_cache.json"
ROCK_VO_MID_DIP_EQ = "equalizer=f=2200:t=q:w=1.2:g=-2.0"
VOCAL_VO_PRESENCE_CARVE_EQ = "equalizer=f=1450:t=q:w=1.1:g=-3.5,equalizer=f=2650:t=q:w=1.2:g=-3.5"
TTS_VOCAL_FRY_MIN_F0_HZ = 68.0
_DEFAULT_WHISPER_MODEL = Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo.bin"

TRIM_ONLY_VO_FILTER = (
    "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-55dB:start_silence=0.05:detection=peak,"
    "areverse,silenceremove=start_periods=1:start_duration=0.03:start_threshold=-58dB:start_silence=0.12:detection=peak,areverse"
)

STUDIO_DRY_CORE_FILTER = (
    "highpass=f=90,"
    "afftdn=nr=10:nf=-42:tn=1,"
    "equalizer=f=250:width_type=q:w=1.3:g=-1.5,"
    "equalizer=f=380:width_type=q:w=1.4:g=-1.2,"
    "equalizer=f=2300:width_type=q:w=1.2:g=1.0,"
    "treble=f=6000:g=-2.5,"
    "lowpass=f=9200,"
    "acompressor=threshold=-22dB:ratio=2.0:attack=15:release=250:makeup=2.5dB,"
    "loudnorm=I=-16:TP=-1.5:LRA=8,"
    "volume=0.6dB"
)

STUDIO_DRY_VO_FILTER = f"{TRIM_ONLY_VO_FILTER},{STUDIO_DRY_CORE_FILTER}"


class VoiceoverDurationOverflowError(RuntimeError):
    """Raised when a narration cue exceeds max_dur_s (never stretch voice with atempo > 1.0)."""


class SameLanguageAudioOverlapError(RuntimeError):
    """Raised when synthetic narration on A4 overlaps same-language live speech on A1."""


def _norm_lang(lang: str) -> str:
    clean = (lang or "en").strip().lower()
    return "ua" if clean == "uk" else clean


def get_audio_duration(path: Path) -> float:
    if path.suffix.lower() == ".wav" and path.exists():
        try:
            with wave.open(str(path), "rb") as wf:
                fr = wf.getframerate()
                nf = wf.getnframes()
                if fr > 0 and nf >= 0:
                    return nf / float(fr)
        except Exception:
            pass
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    out = subprocess.check_output(
        [
            ffprobe_bin, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    ).decode("utf-8", errors="replace").strip()
    return float(out)


def has_studio_dry_marker(wav_path: Path) -> bool:
    """Check whether a WAV stem was already processed through STUDIO_DRY_CORE_FILTER or Unison VO Studio human mastering."""
    sidecar = wav_path.with_suffix(wav_path.suffix + ".studio_dry")
    if sidecar.exists():
        return True
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin, "-v", "error",
                "-show_entries", "format_tags=comment",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(wav_path),
            ],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace")
        return ("agvs_studio_dry=1" in out) or ("agvs_human_vo=1" in out)
    except Exception:
        return False


def is_human_vo_stem(wav_path: Path) -> bool:
    """Return True iff `wav_path` originated from a real human recording (`human_vo/` / `agvs_human_vo=1`)."""
    sidecar = wav_path.with_suffix(wav_path.suffix + ".studio_dry")
    if sidecar.exists():
        try:
            if "human_vo" in sidecar.read_text(encoding="utf-8", errors="ignore"):
                return True
        except OSError:
            pass
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin, "-v", "error",
                "-show_entries", "format_tags=comment",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(wav_path),
            ],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace")
        return "agvs_human_vo=1" in out
    except Exception:
        return False


def pace_and_normalize_vo_cue(
    raw_wav: Path,
    out_wav: Path,
    max_dur_s: float,
    already_studio_dry: bool | None = None,
) -> tuple[Path, str]:
    """
    Trim leading/trailing silence and normalize VO cue to -16 LUFS in a SINGLE Studio-Dry pass.
    Raises VoiceoverDurationOverflowError if trimmed duration exceeds max_dur_s (zero atempo > 1.0).
    """
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    is_dry = has_studio_dry_marker(raw_wav) if already_studio_dry is None else bool(already_studio_dry)
    is_human = is_human_vo_stem(raw_wav)
    if is_dry and is_human:
        # Gentle full-bandwidth 48kHz human VO broadcast presence leveling (-16.2 LUFS target, -1.5 dBTP ceiling, zero 9.2kHz TTS lowpass)
        human_pre = f"{TRIM_ONLY_VO_FILTER},acompressor=threshold=-21dB:ratio=1.8:attack=16:release=240:makeup=1.2dB"
        p1 = subprocess.run(
            [
                ffmpeg_bin, "-hide_banner", "-i", str(raw_wav),
                "-af", f"{human_pre},loudnorm=I=-16.2:TP=-1.5:LRA=11.0:print_format=json",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
        )
        gain_db = 2.0
        m_ln = re.search(r"\{\s*\"input_i\"\s*:[\s\S]*?\}", p1.stderr or "")
        if m_ln:
            try:
                st_ln = json.loads(m_ln.group(0))
                in_i = float(st_ln["input_i"])
                if math.isfinite(in_i) and in_i > -65.0:
                    gain_db = max(-10.0, min(10.0, -16.2 - in_i))
            except Exception:
                gain_db = 2.0
        applied_filter = f"{human_pre},volume={gain_db:.2f}dB,alimiter=limit=0.841:attack=5:release=65:level=false"
    else:
        applied_filter = TRIM_ONLY_VO_FILTER if is_dry else STUDIO_DRY_VO_FILTER

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = out_wav.with_name(f"{out_wav.stem}.tmp_vo.wav")
    meta_comment = "comment=agvs_studio_dry=1;agvs_human_vo=1" if is_human else "comment=agvs_studio_dry=1"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-i", str(raw_wav),
            "-filter:a", applied_filter,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            "-metadata", meta_comment,
            str(tmp_wav),
        ],
        check=True,
        capture_output=True,
    )

    dur = get_audio_duration(tmp_wav)
    if dur > float(max_dur_s) + 0.05:
        tmp_wav.unlink(missing_ok=True)
        raise VoiceoverDurationOverflowError(
            f"Voiceover cue '{raw_wav.name}' trimmed duration ({dur:.2f}s) exceeds max_dur_s ({max_dur_s:.2f}s). "
            "Shorten narration copy or widen the cut window instead of time-stretching speech."
        )

    tmp_wav.replace(out_wav)
    return out_wav, applied_filter


def master_outro_fade_filter(total_dur_s: float, fade_dur_s: float = 2.2) -> str:
    """Return the synchronized Half-Sine S-curve outro audio fade filter."""
    st = max(0.0, float(total_dur_s) - float(fade_dur_s))
    return f"afade=t=out:st={st:.2f}:d={fade_dur_s:.2f}:curve=hsin"


def measure_volume_stats(
    audio_path: Path,
    highpass_hz: int | None = None,
    start_s: float = 0.0,
    dur_s: float | None = None,
) -> dict[str, float]:
    """
    Measure mean_volume and max_volume in dB via ffmpeg volumedetect (optionally on `[start_s, start_s + dur_s]`).
    When highpass_hz is specified, cascades two 2-pole Butterworth high-pass stages (24 dB/oct)
    so heavy sub-bass (< 80 Hz) cannot skew midrange perceived loudness.
    """
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    af = f"highpass=f={int(highpass_hz)},highpass=f={int(highpass_hz)},volumedetect" if highpass_hz else "volumedetect"
    trim_args: list[str] = []
    if start_s > 0.001:
        trim_args.extend(["-ss", f"{start_s:.3f}"])
    if dur_s is not None and dur_s > 0.5:
        trim_args.extend(["-t", f"{dur_s:.3f}"])
    out = subprocess.check_output(
        [ffmpeg_bin, *trim_args, "-i", str(audio_path), "-af", af, "-f", "null", "-"],
        stderr=subprocess.STDOUT,
    ).decode("utf-8", errors="replace")

    mean_vol = -16.0
    max_vol = -1.0
    for line in out.splitlines():
        if "mean_volume:" in line:
            try:
                mean_vol = float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except ValueError:
                pass
        elif "max_volume:" in line:
            try:
                max_vol = float(line.split("max_volume:")[1].split("dB")[0].strip())
            except ValueError:
                pass
    return {"mean_volume": mean_vol, "max_volume": max_vol}


def measure_mean_volume_db(audio_path: Path, highpass_hz: int | None = 180) -> float:
    return measure_volume_stats(audio_path, highpass_hz=highpass_hz)["mean_volume"]


def measure_integrated_lufs(
    audio_path: Path,
    start_s: float = 0.0,
    dur_s: float | None = None,
) -> float | None:
    """Measure EBU R128 integrated loudness (LUFS) via ffmpeg `ebur128` (optionally on `[start_s, start_s + dur_s]`)."""
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    trim_args: list[str] = []
    if start_s > 0.001:
        trim_args.extend(["-ss", f"{start_s:.3f}"])
    if dur_s is not None and dur_s > 0.5:
        trim_args.extend(["-t", f"{dur_s:.3f}"])
    try:
        out = subprocess.check_output(
            [ffmpeg_bin, *trim_args, "-i", str(audio_path), "-af", "ebur128", "-f", "null", "-"],
            stderr=subprocess.STDOUT,
        ).decode("utf-8", errors="replace")
        summary_lines = [ln.strip() for ln in out.splitlines() if "I:" in ln and "LUFS" in ln]
        if summary_lines:
            val = float(summary_lines[-1].split("I:")[1].split("LUFS")[0].strip())
            if -70.0 < val <= 0.0:
                return val
    except Exception:
        pass
    return None


def is_mellow_bgm_track(bgm_path: Path) -> bool:
    """Detect mellow/chillhop/ambient tracks via keywords or BPM < 95."""
    s = str(bgm_path).lower()
    keywords = ("chillhop", "chill", "ambient", "warm", "scenic", "lofi")
    if any(kw in s for kw in keywords):
        return True
    m = re.search(r"(\d{2,3})\s*bpm", s)
    if m:
        try:
            if int(m.group(1)) < 95:
                return True
        except ValueError:
            pass
    return False


def is_rock_or_punchy_bgm_track(bgm_path: Path | str) -> bool:
    """Detect high-energy rock / aggressive / punchy guitar BGM tracks that benefit from 2.2 kHz VO midrange ducking."""
    p = Path(str(bgm_path))
    if is_mellow_bgm_track(p):
        return False
    s = str(bgm_path).lower().replace("\\", "/")
    rock_keywords = (
        "03_punchy_climbs",
        "punchy",
        "aggressive",
        "rock",
        "metal",
        "punk",
        "guitar",
        "overdrive",
        "riff",
        "energetic",
        "driving",
        "personal_music/",
        "matched_ride_music/",
    )
    return any(kw in s for kw in rock_keywords)


def is_vocal_bgm_track(bgm_path: Path | str, meta: dict[str, Any] | None = None) -> bool:
    """Return True when a BGM track likely contains sung lead vocals in the 1.0–3.2 kHz speech band."""
    if isinstance(meta, dict) and "has_vocals" in meta and meta["has_vocals"] is not None:
        return bool(meta["has_vocals"])
    s = str(bgm_path).lower().replace("\\", "/")
    fname = Path(s).stem
    if any(tok in fname for tok in ("instrument", "_instruments", "backing_no_vocals", "no_vocal", "novocal", "karaoke")):
        return False
    if any(tok in s for tok in ("personal_music/", "matched_ride_music/", "itunes media/music/")):
        return True
    if any(tok in fname for tok in ("vocal", "lyric", "_feat_", "duet", "choir", "singer")):
        return True
    return False


def resolve_epidemic_instrumental_stem(
    bgm_path: Path | str,
    studio_root: Path | None = None,
) -> Path | None:
    """Locate an Epidemic Sound vocal-free backing stem (`stems/<stem>/instruments.*` or `*_INSTRUMENTS.*`) if available.

    If a 4-stem folder (`drums`, `bass`, `instruments`) was downloaded via `agvs_core.epidemic_sound --stems`,
    combines `drums + bass + instruments` (excluding `melody`/lead vocals) into a cached `backing_no_vocals.wav`
    so rhythm & bass punch stay intact while sung lead vocals drop out completely under speech.
    """
    p = Path(str(bgm_path))
    if not p.is_absolute() and not p.exists():
        root = studio_root or get_studio_root()
        cand_rel = root / p
        if cand_rel.exists():
            p = cand_rel
    if not p.exists():
        return None
    if not is_vocal_bgm_track(p):
        return None

    parent = p.parent
    stem_name = p.stem

    for ext in (p.suffix, ".mp3", ".wav", ".m4a"):
        cand = parent / f"{stem_name}_INSTRUMENTS{ext}"
        if cand.exists():
            return cand

    stems_dir = parent / "stems" / stem_name
    if stems_dir.exists() and stems_dir.is_dir():
        cached_backing = stems_dir / "backing_no_vocals.wav"
        if cached_backing.exists() and cached_backing.stat().st_size > 4096:
            return cached_backing
        part_files: list[Path] = []
        for part in ("drums", "bass", "instruments"):
            found = next(
                (stems_dir / f"{part}{ext}" for ext in (".wav", ".mp3", ".m4a") if (stems_dir / f"{part}{ext}").exists()),
                None,
            )
            if found is not None:
                part_files.append(found)
        if len(part_files) >= 2:
            ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
            in_args: list[str] = []
            for pf in part_files:
                in_args.extend(["-i", str(pf)])
            mix_lbls = "".join(f"[{i}:a]" for i in range(len(part_files)))
            res = subprocess.run(
                [
                    ffmpeg_bin, "-y", *in_args,
                    "-filter_complex", f"{mix_lbls}amix=inputs={len(part_files)}:duration=longest:dropout_transition=0:normalize=0[out]",
                    "-map", "[out]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(cached_backing),
                ],
                capture_output=True,
                check=False,
            )
            if res.returncode == 0 and cached_backing.exists():
                return cached_backing
        if len(part_files) == 1:
            return part_files[0]

    return None


def build_vocal_stem_duck_blend_weights(
    speech_windows: list[tuple[float, float]],
    ramp_s: float = BGM_DUCK_RAMP_S,
    merge_gap_s: float = BGM_SPEECH_MERGE_GAP_S,
) -> tuple[str, str]:
    """Return `(full_vocal_weight_expr, inst_stem_weight_expr)` crossfading `1->0` / `0->1` across merged speech windows."""
    merged = merge_speech_windows(speech_windows, min_gap_s=merge_gap_s)
    if not merged:
        return "1.0", "0.0"
    full_expr = build_bgm_ducking_volume_expr(merged, duck_db=80.0, ramp_s=ramp_s, merge_gap_s=merge_gap_s)
    inst_expr = f"max(0.0,min(1.0,1.0-({full_expr})))"
    return full_expr, inst_expr


def calculate_bgm_gains(
    bgm_path: Path,
    target_riding_db: float | None = None,
    target_ducked_db: float | None = None,
    max_peak_headroom_db: float = -1.5,
    base_riding_db: float = DEFAULT_BGM_RIDING_DB,
    duck_amount_db: float = DEFAULT_BGM_DUCK_DB,
    mellow_boost_db: float = 1.5,
    max_riding_lufs: float = MAX_BGM_RIDING_LUFS,
    max_ducked_lufs: float = MAX_BGM_DUCKED_LUFS,
    start_s: float = 0.0,
    dur_s: float | None = None,
) -> dict[str, Any]:
    """
    Calculate broadcast-balanced BGM fader gains, 180Hz midrange RMS, EBU R128 LUFS ceiling,
    1.8kHz presence EQ, and peak headroom guard (measured on the active `[start_s, start_s + dur_s]` slice).
    """
    raw_stats = measure_volume_stats(bgm_path, highpass_hz=None, start_s=start_s, dur_s=dur_s)
    mid_stats = measure_volume_stats(bgm_path, highpass_hz=180, start_s=start_s, dur_s=dur_s)
    raw_lufs = measure_integrated_lufs(bgm_path, start_s=start_s, dur_s=dur_s)
    raw_mean_db = raw_stats["mean_volume"]
    raw_max_db = raw_stats["max_volume"]
    midrange_mean_db = mid_stats["mean_volume"]

    is_mellow = is_mellow_bgm_track(bgm_path)
    is_rock = is_rock_or_punchy_bgm_track(bgm_path)
    applied_mellow_boost = round(float(mellow_boost_db), 2) if is_mellow else 0.0
    eq_filter = "equalizer=f=1800:t=q:w=1.2:g=2.0" if is_mellow else ""
    vo_mid_duck_eq = ROCK_VO_MID_DIP_EQ if is_rock else ""

    eff_riding_db = (
        round(float(base_riding_db) + applied_mellow_boost, 2)
        if target_riding_db is None
        else float(target_riding_db)
    )
    eff_ducked_db = (
        round(eff_riding_db - float(duck_amount_db), 2)
        if target_ducked_db is None
        else float(target_ducked_db)
    )

    safe_peak_ceiling = -2.0 if is_mellow else float(max_peak_headroom_db)
    max_allowed_gain_db = round(safe_peak_ceiling - raw_max_db, 1)

    desired_riding_gain_db = round(eff_riding_db - midrange_mean_db, 1)
    riding_gain_db = min(desired_riding_gain_db, max_allowed_gain_db)

    # EBU R128 LUFS Ceiling Guard: prevent hot-mastered tracks (-8..-11 LUFS) from overpowering narration
    eq_lufs_bump = 0.8 if is_mellow else 0.0
    if raw_lufs is not None and target_riding_db is None:
        lufs_riding_cap_gain = round(float(max_riding_lufs) - (raw_lufs + eq_lufs_bump), 1)
        riding_gain_db = min(riding_gain_db, lufs_riding_cap_gain)

    actual_duck_db = round(eff_riding_db - eff_ducked_db, 1)
    ducked_gain_db = round(riding_gain_db - actual_duck_db, 1)

    if raw_lufs is not None and target_ducked_db is None:
        eff_max_ducked_lufs = (
            float(max_ducked_lufs) - (float(duck_amount_db) - DEFAULT_BGM_DUCK_DB)
            if abs(float(max_ducked_lufs) - MAX_BGM_DUCKED_LUFS) < 1e-6
            else float(max_ducked_lufs)
        )
        lufs_ducked_cap_gain = round(eff_max_ducked_lufs - (raw_lufs + eq_lufs_bump), 1)
        ducked_gain_db = min(ducked_gain_db, lufs_ducked_cap_gain)

    swell_boost_db = round(riding_gain_db - ducked_gain_db, 1)

    return {
        "raw_mean_db": raw_mean_db,
        "raw_lufs": raw_lufs,
        "midrange_mean_db": midrange_mean_db,
        "raw_max_db": raw_max_db,
        "is_mellow": is_mellow,
        "is_rock_or_punchy": is_rock,
        "mellow_boost_db": applied_mellow_boost,
        "target_riding_db": eff_riding_db,
        "target_ducked_db": eff_ducked_db,
        "base_target_riding_db": float(base_riding_db),
        "base_target_ducked_db": round(float(base_riding_db) - float(duck_amount_db), 2),
        "max_allowed_gain_db": max_allowed_gain_db,
        "riding_gain_db": riding_gain_db,
        "ducked_gain_db": ducked_gain_db,
        "swell_boost_db": swell_boost_db,
        "eq_filter": eq_filter,
        "vo_mid_duck_eq": vo_mid_duck_eq,
    }


def compute_bgm_ducked_gain_db(bgm_path: Path, target_ducked_mean_db: float | None = None) -> float:
    res = calculate_bgm_gains(bgm_path, target_ducked_db=target_ducked_mean_db)
    return float(res["ducked_gain_db"])


def merge_speech_windows(
    windows: list[tuple[float, float]],
    min_gap_s: float = BGM_SPEECH_MERGE_GAP_S,
) -> list[tuple[float, float]]:
    """Merge overlapping or closely spaced speech windows (`<= 2.5s` default) to prevent BGM pumping in breathing pauses."""
    cleaned = sorted((max(0.0, float(s)), max(0.0, float(e))) for s, e in windows if float(e) > float(s))
    if not cleaned:
        return []
    merged: list[tuple[float, float]] = [cleaned[0]]
    for st, ed in cleaned[1:]:
        prev_st, prev_ed = merged[-1]
        if st <= prev_ed + min_gap_s:
            merged[-1] = (prev_st, max(prev_ed, ed))
        else:
            merged.append((st, ed))
    return merged


def detect_stem_speech_subwindows(
    stem_path: Path,
    cut_start_s: float,
    stem_in_s: float = 0.0,
    dur_s: float | None = None,
    min_gap_s: float = 2.6,
) -> list[tuple[float, float]]:
    """
    Detects active spoken phrase windows `[global_start_s, global_end_s]` inside a dialogue stem
    so leading/trailing dead air and >1.15s silent pauses let Track A2 music breathe naturally.
    """
    import array as _array

    if not stem_path.exists():
        return [(cut_start_s, cut_start_s + (dur_s or 0.0))] if dur_s and dur_s > 0 else []

    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    trim_args: list[str] = []
    if stem_in_s > 0.001:
        trim_args.extend(["-ss", f"{stem_in_s:.3f}"])
    if dur_s is not None and dur_s > 0:
        trim_args.extend(["-t", f"{dur_s:.3f}"])

    res = subprocess.run(
        [
            ffmpeg_bin,
            *trim_args,
            "-i",
            str(stem_path),
            "-af",
            "highpass=f=240,lowpass=f=3600",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or len(res.stdout) < 3200:
        return [(cut_start_s, cut_start_s + (dur_s or 0.0))] if dur_s and dur_s > 0 else []

    samples = _array.array("h", res.stdout)
    sr = 16000
    step = 3200  # 0.20s
    total_local_s = len(samples) / float(sr)
    raw_wins: list[tuple[float, float]] = []
    for idx in range(0, len(samples) - step + 1, step):
        chunk = samples[idx : idx + step]
        rms = math.sqrt(sum(int(x) * int(x) for x in chunk) / float(step))
        if rms >= 820.0:
            t0 = max(0.0, (idx / float(sr)) - 0.12)
            t1 = min(total_local_s, ((idx + step) / float(sr)) + 0.22)
            raw_wins.append((cut_start_s + t0, cut_start_s + t1))

    if not raw_wins:
        return [(cut_start_s, cut_start_s + (dur_s or total_local_s))]
    return merge_speech_windows(raw_wins, min_gap_s=min_gap_s)


def compute_bgm_dynamic_lift_curve(
    bgm_path: Path,
    src_in_s: float = 0.0,
    seg_dur_s: float | None = None,
    riding_gain_db: float = 0.0,
    max_lift_db: float = 8.5,
    safe_peak_ceiling_db: float = -1.5,
    block_s: float = 3.0,
) -> list[tuple[float, float]]:
    """
    Computes a smooth broadcast fader-lift envelope `[(local_t_s, lift_db), ...]` for dynamic
    commercial tracks (e.g. AC/DC "Thunderstruck" where the solo-guitar intro is ~10 dB quieter
    than the full-band chorus) so quiet intros & mid-song bridges play at full `-15.5 LUFS`
    open presence without clipping or chorus jumps. Returns `[]` on flat-mastered tracks.
    """
    import array as _array

    if not bgm_path.exists():
        return []
    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    ss_args = ["-ss", f"{max(0.0, src_in_s):.3f}"] if src_in_s > 0.001 else []
    t_args = ["-t", f"{seg_dur_s:.3f}"] if seg_dur_s and seg_dur_s > 0 else []

    res = subprocess.run(
        [
            ffmpeg_bin,
            *ss_args,
            *t_args,
            "-i",
            str(bgm_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or len(res.stdout) < 16000:
        return []

    samples = _array.array("h", res.stdout)
    sr = 16000
    blk_len = max(4000, int(round(block_s * sr)))
    alpha = 0.932  # 180 Hz 1-pole high-pass at 16 kHz

    blocks: list[tuple[float, float, float]] = []
    prev_x = 0.0
    prev_y = 0.0
    for start_idx in range(0, len(samples), blk_len):
        end_idx = min(len(samples), start_idx + blk_len)
        if end_idx - start_idx < sr:
            break
        sum_hp_sq = 0.0
        peak_abs = 1
        for s_val in samples[start_idx:end_idx]:
            x = float(s_val)
            y = alpha * (prev_y + x - prev_x)
            prev_x = x
            prev_y = y
            sum_hp_sq += y * y
            a = abs(int(s_val))
            if a > peak_abs:
                peak_abs = a
        n_s = float(end_idx - start_idx)
        hp_rms = math.sqrt(sum_hp_sq / n_s) / 32768.0
        hp_db = 20.0 * math.log10(max(1e-6, hp_rms))
        pk_db = 20.0 * math.log10(max(1e-6, peak_abs / 32768.0))
        center_t = round((start_idx + 0.5 * n_s) / float(sr), 2)
        blocks.append((center_t, hp_db, pk_db))

    active_dbs = sorted(b[1] for b in blocks if b[1] > -44.0)
    if len(active_dbs) < 3:
        return []
    ref_db = active_dbs[min(len(active_dbs) - 1, int(round(0.80 * (len(active_dbs) - 1))))]
    if (ref_db - active_dbs[0]) < 2.2:
        return []

    raw_lifts: list[float] = []
    target_block_ceiling_db = -16.2
    for _ct, hp_db, pk_db in blocks:
        if hp_db <= -44.0:
            raw_lifts.append(0.0)
            continue
        needed = max(0.0, min(ref_db - hp_db, target_block_ceiling_db - (hp_db + float(riding_gain_db))))
        eff_peak_ceil = -0.3 if (hp_db + float(riding_gain_db)) < -18.5 else float(safe_peak_ceiling_db)
        headroom = max(0.0, eff_peak_ceil - (pk_db + float(riding_gain_db)))
        raw_lifts.append(min(float(max_lift_db), needed, headroom))

    smoothed: list[float] = []
    for i in range(len(raw_lifts)):
        if i == 0:
            val = 0.65 * raw_lifts[0] + 0.35 * raw_lifts[min(1, len(raw_lifts) - 1)]
        elif i == len(raw_lifts) - 1:
            val = 0.35 * raw_lifts[i - 1] + 0.65 * raw_lifts[i]
        else:
            val = 0.25 * raw_lifts[i - 1] + 0.50 * raw_lifts[i] + 0.25 * raw_lifts[i + 1]
        smoothed.append(round(val, 2))

    if max(smoothed, default=0.0) < 1.2:
        return []

    total_seg_s = round(len(samples) / float(sr), 2)
    pts: list[tuple[float, float]] = [(0.0, smoothed[0])]
    for (ct, _hp, _pk), l_val in zip(blocks, smoothed):
        pts.append((ct, l_val))
    pts.append((total_seg_s, smoothed[-1]))
    return pts


def build_dynamic_lift_volume_expr(lift_points: list[tuple[float, float]]) -> str:
    """Builds an FFmpeg `volume` dB expression from `compute_bgm_dynamic_lift_curve()` points."""
    if not lift_points or len(lift_points) < 2:
        return ""
    dedup: list[tuple[float, float]] = []
    for t_val, g_val in sorted(lift_points, key=lambda x: x[0]):
        if dedup and abs(t_val - dedup[-1][0]) < 0.05:
            dedup[-1] = (t_val, g_val)
        else:
            dedup.append((t_val, g_val))
    if len(dedup) < 2:
        return ""

    expr = f"{dedup[-1][1]:.2f}"
    for idx in range(len(dedup) - 2, -1, -1):
        t0, g0 = dedup[idx]
        t1, g1 = dedup[idx + 1]
        dt = max(0.05, t1 - t0)
        seg = f"({g0:.2f}+({g1 - g0:.2f})*(t-{t0:.2f})/{dt:.2f})"
        cond = f"lt(t,{t1:.2f})" if idx == 0 else f"between(t,{t0:.2f},{t1:.2f})"
        expr = f"if({cond},{seg},{expr})"
    return f"({expr})*0.11512925"


def _reduce_balanced_fn(terms: list[str], fn_name: str) -> str:
    """Combine FFmpeg expression terms in an `O(log2 N)` balanced tree so `libavutil/eval.c` never hits nesting limits."""
    if not terms:
        return "1.0"
    layer = list(terms)
    while len(layer) > 1:
        nxt_layer: list[str] = []
        for idx in range(0, len(layer), 2):
            if idx + 1 < len(layer):
                nxt_layer.append(f"{fn_name}({layer[idx]},{layer[idx + 1]})")
            else:
                nxt_layer.append(layer[idx])
        layer = nxt_layer
    return layer[0]


def build_bgm_ducking_volume_expr(
    speech_windows: list[tuple[float, float]],
    duck_db: float = DEFAULT_BGM_DUCK_DB,
    ramp_s: float = BGM_DUCK_RAMP_S,
    merge_gap_s: float = BGM_SPEECH_MERGE_GAP_S,
) -> str:
    """
    Build a deterministic FFmpeg keyframed `volume` expression that smoothly ducks BGM by `duck_db`
    across merged speech windows (`vo_cues` + `boosted_dialogs`, merging `< 2.5s` pauses) with zero pumping.
    """
    merged = merge_speech_windows(speech_windows, min_gap_s=merge_gap_s)
    if not merged or duck_db <= 0:
        return "1.0"

    duck_lin = round(10.0 ** (-abs(float(duck_db)) / 20.0), 4)
    ramp = max(0.05, float(ramp_s))

    terms: list[str] = []
    for st, ed in merged:
        a0 = max(0.0, round(st - ramp, 2))
        a1 = round(st, 2)
        b0 = round(ed, 2)
        b1 = round(ed + ramp, 2)
        down_span = max(0.05, round(a1 - a0, 2))
        term = (
            f"if(between(t,{a0:.2f},{a1:.2f}),1.0-(1.0-{duck_lin})*(t-{a0:.2f})/{down_span:.2f},"
            f"if(between(t,{a1:.2f},{b0:.2f}),{duck_lin},"
            f"if(between(t,{b0:.2f},{b1:.2f}),{duck_lin}+(1.0-{duck_lin})*(t-{b0:.2f})/{ramp:.2f},1.0)))"
        )
        terms.append(term)

    return _reduce_balanced_fn(terms, "min")


def build_bgm_vo_midrange_duck_filter(
    vo_windows: list[tuple[float, float]],
    bgm_track: Path | str,
    bgm_tracks_spec: list[dict[str, Any]] | None = None,
    total_dur_s: float | None = None,
    ramp_s: float = BGM_DUCK_RAMP_S,
    studio_root: Path | None = None,
) -> str:
    """
    Build active-during-speech spectral anti-masking filters on `A2` BGM while leaving VO-free swells untouched:
      - Vocal tracks without a separate Epidemic Sound instrumental stem (`is_vocal_bgm_track == True`):
        carves `-3.5 dB` across the `1.0–3.2 kHz` sung-vocal formant band (`1450 Hz` & `2650 Hz`, `VOCAL_VO_PRESENCE_CARVE_EQ`)
        so sung lyrics never clash with spoken narration/dialogue.
      - High-energy rock / punchy guitar tracks (`is_rock_or_punchy_bgm_track == True`):
        applies `-2.0 dB` @ `2.2 kHz` (`ROCK_VO_MID_DIP_EQ`).
    """
    merged_vo = merge_speech_windows(vo_windows, min_gap_s=BGM_SPEECH_MERGE_GAP_S)
    if not merged_vo:
        return ""

    vocal_spans: list[tuple[float, float]] = []
    rock_spans: list[tuple[float, float]] = []
    max_t = float(total_dur_s) if total_dur_s is not None and total_dur_s > 0 else max(ed for _, ed in merged_vo) + 10.0
    if bgm_tracks_spec and len(bgm_tracks_spec) > 0:
        for b_item in bgm_tracks_spec:
            if not isinstance(b_item, dict) or not b_item.get("file"):
                continue
            bst = max(0.0, float(b_item.get("start_s", 0.0)))
            bend = min(max_t, float(b_item.get("end_s", max_t)))
            if bend <= bst:
                continue
            b_file = b_item["file"]
            has_inst_stem = resolve_epidemic_instrumental_stem(b_file, studio_root=studio_root) is not None
            if not has_inst_stem and is_vocal_bgm_track(b_file, meta=b_item):
                vocal_spans.append((bst, bend))
            if is_rock_or_punchy_bgm_track(b_file):
                rock_spans.append((bst, bend))
    else:
        has_inst_stem = resolve_epidemic_instrumental_stem(bgm_track, studio_root=studio_root) is not None
        if not has_inst_stem and is_vocal_bgm_track(bgm_track):
            vocal_spans.append((0.0, max_t))
        if is_rock_or_punchy_bgm_track(bgm_track):
            rock_spans.append((0.0, max_t))

    pad = max(0.05, float(ramp_s) * 0.5)

    def _intersect_enable(target_spans: list[tuple[float, float]]) -> str:
        overlaps: list[tuple[float, float]] = []
        for vst, ved in merged_vo:
            for tst, ted in target_spans:
                ov_st = max(vst, tst)
                ov_ed = min(ved, ted)
                if ov_ed > ov_st + 0.05:
                    overlaps.append((max(0.0, ov_st - pad), min(max_t, ov_ed + pad)))
        merged_ov = merge_speech_windows(overlaps, min_gap_s=BGM_SPEECH_MERGE_GAP_S)
        if not merged_ov:
            return ""
        return "+".join(f"between(t,{st:.2f},{ed:.2f})" for st, ed in merged_ov)

    chain_parts: list[str] = []
    vocal_enable = _intersect_enable(vocal_spans)
    if vocal_enable:
        for eq_stage in VOCAL_VO_PRESENCE_CARVE_EQ.split(","):
            chain_parts.append(f"{eq_stage}:enable='{vocal_enable}'")

    rock_enable = _intersect_enable(rock_spans)
    if rock_enable:
        chain_parts.append(f"{ROCK_VO_MID_DIP_EQ}:enable='{rock_enable}'")

    return ",".join(chain_parts)


def verify_no_same_language_vo_dialog_overlap(
    vo_cues: list[dict[str, Any]],
    live_dialogs: list[dict[str, Any]],
    edition_lang: str = "en",
    tolerance_s: float = 0.15,
) -> None:
    """
    Enforce Same-Language Live Dialogue Honor Law:
    A4 narration in `edition_lang` must never overlap live A1 camera speech in the SAME language.
    Foreign-language camera speech under translated VO is allowed (camera speech is ducked).
    """
    ed_norm = _norm_lang(edition_lang)
    for cue in vo_cues:
        vo_st = float(cue["start_s"])
        vo_ed = float(cue["end_s"]) if "end_s" in cue else vo_st + float(cue.get("dur_s", cue.get("max_dur_s", 0.0)))
        for dlg in live_dialogs:
            dlg_lang = _norm_lang(str(dlg.get("spoken_lang", "")))
            if not dlg_lang or dlg_lang != ed_norm:
                continue
            d_st = float(dlg["start_s"])
            d_ed = float(dlg["end_s"]) if "end_s" in dlg else d_st + float(dlg.get("dur", dlg.get("dur_s", 0.0)))
            overlap = min(vo_ed, d_ed) - max(vo_st, d_st)
            if overlap > tolerance_s:
                raise SameLanguageAudioOverlapError(
                    f"Edition [{edition_lang}] VO cue '{cue.get('id', '?')}' [{vo_st:.2f}s..{vo_ed:.2f}s] overlaps "
                    f"same-language live camera speech [{d_st:.2f}s..{d_ed:.2f}s] by {overlap:.2f}s."
                )


def filter_vo_cues_for_same_language_dialog(vo_cues: list, dialog_windows_by_lang: dict, lang: str) -> list:
    same_lang_windows = dialog_windows_by_lang.get(_norm_lang(lang), dialog_windows_by_lang.get(lang, []))
    if not same_lang_windows:
        return vo_cues
    filtered = []
    for cue in vo_cues:
        st, ed = cue[1], cue[2]
        overlaps = any(max(st, d_st) < min(ed, d_ed) - 0.15 for d_st, d_ed in same_lang_windows)
        if not overlaps:
            filtered.append(cue)
    return filtered


def load_sfx_catalog(sfx_catalog_path: Path | None = None) -> list[dict[str, Any]]:
    if sfx_catalog_path is None:
        sfx_catalog_path = get_studio_root() / "03_Audio_Library" / "02_SFX" / "catalog.json"
    if not sfx_catalog_path.exists():
        return []
    raw = json.loads(sfx_catalog_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        return list(raw.get("effects") or raw.get("items") or [])
    return []


def resolve_sfx_start_s(
    sfx_relpath: str,
    target_s: float,
    align_peak: bool = False,
    sfx_catalog_path: Path | None = None,
) -> float:
    """
    Resolve timeline start_s for an A3 SFX cue.
    When align_peak=True, shifts start_s earlier by catalog `peak_ms` so the acoustic transient lands on `target_s`.
    """
    if not align_peak:
        return round(float(target_s), 3)

    entries = load_sfx_catalog(sfx_catalog_path)
    norm_rel = sfx_relpath.strip().lstrip("./")
    fname = Path(norm_rel).name
    for entry in entries:
        if entry.get("relpath") == norm_rel or entry.get("path") == norm_rel or entry.get("file") == fname:
            peak_ms = float(entry.get("peak_ms", 0.0))
            return max(0.0, round(float(target_s) - (peak_ms / 1000.0), 3))
    return round(float(target_s), 3)


def prepare_paced_voiceovers(
    proj_dir: Path,
    vo_cues: list[dict[str, Any]],
    languages: tuple[str, ...] = ("en", "ru"),
) -> dict[str, list[tuple[str, float, float, Path]]]:
    """
    Normalize and trim synthesized voiceover stems for each available language without double-dereverb or atempo stretching,
    and enforce non-overlap between adjacent cues.
    """
    resolved_by_lang: dict[str, list[tuple[str, float, float, Path]]] = {}
    if not vo_cues:
        return resolved_by_lang

    import concurrent.futures

    from agvs_core.config import find_human_vo_take

    pace_jobs: list[tuple[Path, Path, float]] = []
    cue_meta_by_lang: dict[str, list[tuple[str, float, Path]]] = {}
    for lang in languages:
        cue_meta_by_lang[lang] = []
        for c_idx, cue in enumerate(vo_cues):
            cue_key = cue["id"]
            start_s = float(cue["start_s"])
            max_dur = float(cue.get("max_dur_s", 25.0))
            raw_wav = resolve_project_scratch_file(proj_dir, f"voiceover_{lang}_{cue_key}.wav")
            paced_wav = resolve_project_scratch_file(
                proj_dir, f"voiceover_{lang}_{cue_key}_paced.wav", for_write=raw_wav.exists()
            )
            if raw_wav.exists():
                eff_max_dur = max_dur
                # Allow natural human VO cadence to breathe into open post-cue gap (up to next VO cue - 0.15s)
                if is_human_vo_stem(raw_wav) or find_human_vo_take(proj_dir, lang, cue_key) is not None:
                    if c_idx + 1 < len(vo_cues):
                        next_cue_st = float(vo_cues[c_idx + 1]["start_s"])
                        eff_max_dur = max(max_dur, next_cue_st - start_s - 0.15)
                    else:
                        eff_max_dur = max(max_dur, max_dur + 4.0)
                up_to_date = (
                    paced_wav.exists()
                    and paced_wav.stat().st_size > 4096
                    and paced_wav.stat().st_mtime >= raw_wav.stat().st_mtime
                )
                if not up_to_date:
                    pace_jobs.append((raw_wav, paced_wav, eff_max_dur))
            cue_meta_by_lang[lang].append((cue_key, start_s, paced_wav))

    if len(pace_jobs) == 1:
        rw, pw, md = pace_jobs[0]
        pace_and_normalize_vo_cue(rw, pw, max_dur_s=md)
    elif len(pace_jobs) > 1:
        from agvs_core.config import get_local_media_workers

        with concurrent.futures.ThreadPoolExecutor(max_workers=get_local_media_workers(len(pace_jobs))) as ex:
            futs = [ex.submit(pace_and_normalize_vo_cue, rw, pw, max_dur_s=md) for rw, pw, md in pace_jobs]
            for fut in concurrent.futures.as_completed(futs):
                fut.result()

    for lang in languages:
        lang_items: list[tuple[str, float, float, Path]] = []
        for cue_key, start_s, paced_wav in cue_meta_by_lang[lang]:
            if paced_wav.exists():
                dur = get_audio_duration(paced_wav)
                lang_items.append((cue_key, start_s, dur, paced_wav))

        for idx in range(len(lang_items) - 1):
            curr_id, curr_st, curr_dur, _ = lang_items[idx]
            next_id, next_st, _, _ = lang_items[idx + 1]
            curr_end = curr_st + curr_dur
            if curr_end > next_st + 0.05:
                raise VoiceoverDurationOverflowError(
                    f"Overlapping voiceover cues in [{lang}]: '{curr_id}' ends at {curr_end:.2f}s, "
                    f"colliding with '{next_id}' at {next_st:.2f}s."
                )
        if lang_items:
            resolved_by_lang[lang] = lang_items

    return resolved_by_lang


def _auto_extend_clipped_speech_tail(
    src_path: Path,
    src_in: float,
    dur: float,
    max_overhang_s: float = 3.6,
) -> float:
    """Detect mid-word or mid-sentence cutoffs via sample-accurate speech-band RMS and auto-extend `dur` to a silence valley.

    Uses `-vn` + post-input `atrim` (NEVER video-keyframe-snapped `-ss` before `-i`, which drifts 1-7s on HEVC GOPs!)
    and scans up to `+max_overhang_s` past `src_in + dur` against the clip's adaptive noise floor so trailing words
    after a brief breath pause (e.g. `"headwind makes it feel... harder!"`) are never chopped mid-thought.
    """
    import array as _array

    if not src_path.exists() or dur <= 0.1:
        return dur
    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    probe_pre_s = min(src_in + dur, 2.0)
    probe_start = max(0.0, src_in + dur - probe_pre_s)
    probe_span = (src_in + dur - probe_start) + max_overhang_s + 0.5
    res = subprocess.run(
        [
            ffmpeg_bin,
            "-vn",
            "-i",
            str(src_path),
            "-af",
            f"atrim=start={probe_start:.3f}:duration={probe_span:.3f},asetpts=PTS-STARTPTS,highpass=f=240,lowpass=f=3600",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or len(res.stdout) < 4000:
        return dur

    samples = _array.array("h", res.stdout)
    sr = 16000
    cut_rel_idx = int(round((src_in + dur - probe_start) * sr))
    win = 1600  # 100 ms window
    step = 800  # 50 ms step
    if cut_rel_idx + win > len(samples):
        return dur

    rms_track: list[tuple[int, float]] = []
    for idx in range(0, len(samples) - win + 1, step):
        c = samples[idx : idx + win]
        rms_v = math.sqrt(sum(int(x) * int(x) for x in c) / float(win))
        rms_track.append((idx, rms_v))
    if not rms_track:
        return dur

    sorted_rms = sorted(r for _, r in rms_track)
    noise_floor = max(120.0, sorted_rms[max(0, int(len(sorted_rms) * 0.20))])
    active_thresh = max(480.0, noise_floor * 2.35)
    quiet_thresh = max(360.0, noise_floor * 1.65)

    # Check if speech is active right across `[-0.18s .. +0.55s]` around the cut point
    near_lo = max(0, cut_rel_idx - int(0.18 * sr))
    near_hi = min(len(samples), cut_rel_idx + int(0.55 * sr))
    near_active = any(r >= active_thresh for idx, r in rms_track if near_lo <= idx <= near_hi)
    if not near_active:
        return dur

    # Scan forward from `cut_rel_idx` until we observe >= 0.45s (9 consecutive 50ms windows) of continuous quiet valley
    quiet_need = 9
    consec_quiet = 0
    valley_start_idx: int | None = None
    for idx, r in rms_track:
        if idx < cut_rel_idx:
            continue
        if (idx - cut_rel_idx) / float(sr) > max_overhang_s:
            break
        if r <= quiet_thresh:
            if consec_quiet == 0:
                valley_start_idx = idx
            consec_quiet += 1
            if consec_quiet >= quiet_need and valley_start_idx is not None:
                ext_s = ((valley_start_idx + win) / float(sr)) - (src_in + dur - probe_start) + 0.22
                new_dur = round(dur + min(max_overhang_s, max(0.0, ext_s)), 3)
                if new_dur > dur + 0.08:
                    print(
                        f"  [SPEECH-GUARD] Extended '{src_path.name}' dialogue stem {dur:.2f}s -> {new_dur:.2f}s "
                        f"(+{new_dur - dur:.2f}s L-cut tail) to prevent mid-sentence cutoff."
                    )
                    return new_dur
                return dur
        else:
            consec_quiet = 0
            valley_start_idx = None
    return dur


def _audit_speech_head_and_modulation(
    src_path: Path,
    src_in: float,
    dur: float,
    cut_num: int | str = "?",
    stem_file: str = "",
) -> None:
    """Audit `boosted_dialogs` start boundary (`src_in`) and speech modulation crest using `-vn` + post-input `atrim`.

    Catches two silent editorial glitches at build time:
    1. Clipped sentence head: `src_in > 0.15s` starts directly inside active speech without a >= 0.15s pre-roll silence valley.
    2. Wind-only / unmodulated stem: 90th-to-20th percentile speech-band RMS ratio < 1.45x (e.g., boosting pure wind noise on a silent cutaway).
    """
    import array as _array

    if not src_path.exists() or dur <= 0.25:
        return
    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    pre_s = min(src_in, 1.5)
    probe_start = max(0.0, src_in - pre_s)
    probe_span = (src_in - probe_start) + min(dur, 12.0)
    res = subprocess.run(
        [
            ffmpeg_bin,
            "-vn",
            "-i",
            str(src_path),
            "-af",
            f"atrim=start={probe_start:.3f}:duration={probe_span:.3f},asetpts=PTS-STARTPTS,highpass=f=240,lowpass=f=3600",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or len(res.stdout) < 4000:
        return
    samples = _array.array("h", res.stdout)
    sr = 16000
    win = 1600  # 100 ms
    step = 800  # 50 ms
    head_rel_idx = int(round((src_in - probe_start) * sr))
    rms_track: list[tuple[int, float]] = []
    for idx in range(0, len(samples) - win + 1, step):
        c = samples[idx : idx + win]
        rms_v = math.sqrt(sum(int(x) * int(x) for x in c) / float(win))
        rms_track.append((idx, rms_v))
    if len(rms_track) < 5:
        return

    in_stem = [r for idx, r in rms_track if idx >= head_rel_idx]
    all_sorted = sorted(r for _, r in rms_track)
    noise_floor = max(120.0, all_sorted[max(0, int(len(all_sorted) * 0.20))])
    active_thresh = max(480.0, noise_floor * 2.35)

    if len(in_stem) >= 6:
        s_in = sorted(in_stem)
        p20 = max(80.0, s_in[int(len(s_in) * 0.20)])
        p90 = s_in[min(len(s_in) - 1, int(len(s_in) * 0.90))]
        if (p90 / p20) < 1.42 and p90 < 900.0:
            print(
                f"  [SPEECH-AUDIT WARNING] Cut {cut_num} ('{stem_file}') has flat speech-band dynamics "
                f"(p90/p20={p90 / p20:.2f}x) — check for wind-only or speech-free stem ducking BGM!"
            )

    if src_in > 0.20 and head_rel_idx >= int(0.20 * sr):
        # Flag if speech energy is continuously active right across `[src_in - 0.15s .. src_in + 0.10s]`
        pre_lo = max(0, head_rel_idx - int(0.20 * sr))
        post_hi = min(len(samples), head_rel_idx + int(0.10 * sr))
        boundary_vals = [r for idx, r in rms_track if pre_lo <= idx <= post_hi]
        if boundary_vals and min(boundary_vals) >= active_thresh:
            print(
                f"  [SPEECH-AUDIT WARNING] Cut {cut_num} ('{stem_file}') starts inside active speech at "
                f"src_in={src_in:.2f}s (no pre-roll silence valley — verify sentence head is not clipped!)."
            )


_GPX_POINTS_CACHE: dict[str, list[tuple[float, float]]] = {}


def _load_cached_gpx_epoch_speeds(gpx_path: Path) -> list[tuple[float, float]]:
    """Parse `(epoch_utc_s, speed_mph)` tuples from a GPX file once per path for fast subclip wind-speed lookup."""
    key = str(gpx_path.resolve())
    if key in _GPX_POINTS_CACHE:
        return _GPX_POINTS_CACHE[key]
    pts_out: list[tuple[float, float]] = []
    if gpx_path.exists():
        try:
            from agvs_core.telemetry_gpx import parse_gpx_with_summary

            pts, *_ = parse_gpx_with_summary(gpx_path)
            for pt in pts:
                t_val = pt.get("time")
                spd_mph = pt.get("speed_mph")
                if spd_mph is None and pt.get("speed_kmh") is not None:
                    spd_mph = float(pt["speed_kmh"]) / 1.609344
                if t_val is not None and spd_mph is not None:
                    if isinstance(t_val, _dt.datetime):
                        ep = t_val.timestamp()
                    else:
                        ep = _dt.datetime.fromisoformat(str(t_val).replace("Z", "+00:00")).timestamp()
                    pts_out.append((ep, float(spd_mph)))
        except Exception:
            pts_out = []
    _GPX_POINTS_CACHE[key] = pts_out
    return pts_out


def _load_project_manifest_if_available(proj_dir: Path | None, raw_dir: Path | None) -> dict[str, Any]:
    for cand_dir in (proj_dir, raw_dir):
        if cand_dir is not None:
            mp = Path(cand_dir) / "project_manifest.json"
            if mp.exists():
                try:
                    data = json.loads(mp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
    return {}


def resolve_cut_speed_mph(
    cut_or_bd: dict[str, Any],
    *,
    cut_meta: dict[str, Any] | None = None,
    manifest: dict[str, Any] | None = None,
    proj_dir: Path | None = None,
    raw_dir: Path | None = None,
) -> float:
    """
    Resolve riding speed (`mph`) for an A1 cut or `boosted_dialogs` entry across:
      1. Explicit `speed_mph` (or `speed_kmh`) on `cut_or_bd` or `cut_meta`
      2. Subclip-window GPX trackpoints (`[matched_gpx_utc + src_in, + dur]`) when GPX is present
      3. `project_manifest.json` `media_inventory[].editorial.speed_mph`
    """
    for obj in (cut_or_bd, cut_meta):
        if isinstance(obj, dict):
            if obj.get("speed_mph") is not None:
                return max(0.0, float(obj["speed_mph"]))
            if obj.get("speed_kmh") is not None:
                return max(0.0, float(obj["speed_kmh"]) / 1.609344)

    eff_manifest = manifest if isinstance(manifest, dict) else _load_project_manifest_if_available(proj_dir, raw_dir)
    src_name = str(
        cut_or_bd.get("source")
        or (cut_meta.get("source") if isinstance(cut_meta, dict) else "")
        or ""
    ).strip()
    if not src_name or not eff_manifest:
        return 0.0

    inv = eff_manifest.get("media_inventory") or eff_manifest.get("media_items") or []
    item = next((m for m in inv if str(m.get("filename", "")).lower() == src_name.lower()), None)
    if not isinstance(item, dict):
        return 0.0

    ed = item.get("editorial") or {}
    if not isinstance(ed, dict):
        return 0.0

    src_in = float(cut_or_bd.get("src_in", cut_meta.get("src_in", 0.0) if isinstance(cut_meta, dict) else 0.0) or 0.0)
    dur = float(
        cut_or_bd.get(
            "stem_dur",
            cut_or_bd.get("dur", cut_meta.get("dur", 0.0) if isinstance(cut_meta, dict) else 0.0),
        )
        or 0.0
    )

    gpx_rel = str(eff_manifest.get("gpx_file") or "").strip()
    matched_utc_str = str(ed.get("matched_gpx_utc") or "").strip()
    if gpx_rel and matched_utc_str and ed.get("in_gpx_ride_window") and dur > 0.0:
        for base_d in (raw_dir, proj_dir):
            if base_d is not None and (Path(base_d) / gpx_rel).exists():
                try:
                    base_ep = _dt.datetime.fromisoformat(matched_utc_str.replace("Z", "+00:00")).timestamp()
                    gpx_pts = _load_cached_gpx_epoch_speeds(Path(base_d) / gpx_rel)
                    win_lo = base_ep + src_in - 1.5
                    win_hi = base_ep + src_in + dur + 1.5
                    win_spds = [spd for ep, spd in gpx_pts if win_lo <= ep <= win_hi]
                    if win_spds:
                        return round(sum(win_spds) / float(len(win_spds)), 2)
                except Exception:
                    pass
                break

    if ed.get("speed_mph") is not None:
        return max(0.0, float(ed["speed_mph"]))
    if ed.get("speed_kmh") is not None:
        return max(0.0, float(ed["speed_kmh"]) / 1.609344)
    return 0.0


def detect_dual_mic_channel_pan_filter(
    media_path: Path | str,
    *,
    start_s: float = 0.0,
    dur_s: float = 12.0,
    ffmpeg_bin: str = "ffmpeg",
) -> str | None:
    """
    Inspect Left (`c0`) vs Right (`c1`) speech-band (`>= 240 Hz`) RMS on DJI OsmoAudio Dual Mic Mini clips.

    DJI Action 5 Pro + 2 wireless Mic Mini transmitters records `TX1` onto Left (`c0`) and `TX2` onto Right (`c1`).
    Without channel routing:
      1. During a solo monologue by one rider (e.g. drafting rider speaking on `c0` while the silent front rider's
         `c1` mic catches raw `12–20 MPH` headwind), summing or leaving raw stereo injects front-mic wind roar AND
         hard-pans the speaker into a single ear.
      2. During 2-person spousal dialogue (`TX1` + `TX2`), raw split stereo hard-pans Rider A to Left and Rider B to Right.

    Returns:
      - `"pan=stereo|c0=c0|c1=c0"` (or `c1`) when one channel dominates by `>= DUAL_MIC_SOLO_ASYMMETRY_DB` (`7.5 dB`),
        isolating the active speaker and muting the silent rider's wind-exposed transmitter.
      - `"pan=stereo|c0=w0*c0+w1*c1|c1=w0*c0+w1*c1"` when split-track dual-mic (`|rms_L - rms_R| >= 1.4 dB` or peak
        delta `>= 1.8 dB`) has speech on both transmitters, centering both voices comfortably across Left and Right.
      - `None` for standard dual-mono single-transmitter clips (`|rms_L - rms_R| < 1.4 dB` and `|pk_L - pk_R| < 1.8 dB`).
    """
    mp = Path(media_path)
    if not mp.exists():
        return None
    probe_dur = max(1.0, min(float(dur_s), 20.0))
    trim_args: list[str] = []
    if start_s > 0.01:
        trim_args.extend(["-ss", f"{float(start_s):.3f}"])
    trim_args.extend(["-t", f"{probe_dur:.3f}"])
    try:
        out = subprocess.check_output(
            [
                ffmpeg_bin,
                "-hide_banner",
                *trim_args,
                "-i",
                str(mp),
                "-vn",
                "-af",
                "highpass=f=240:poles=2,highpass=f=240:poles=2,lowpass=f=4500,astats=metadata=1:reset=0",
                "-f",
                "null",
                "-",
            ],
            stderr=subprocess.STDOUT,
            timeout=10,
        ).decode("utf-8", errors="replace")
    except Exception:
        return None

    ch_rms: dict[int, float] = {}
    ch_peak: dict[int, float] = {}
    cur_ch: int | None = None
    for line in out.splitlines():
        m_ch = re.search(r"Channel:\s*(\d+)", line)
        if m_ch:
            cur_ch = int(m_ch.group(1))
            continue
        if "Overall" in line:
            cur_ch = None
            continue
        if cur_ch in (1, 2):
            m_pk = re.search(r"Peak level dB:\s*(-?\d+(?:\.\d+)?)", line)
            if m_pk and cur_ch not in ch_peak:
                ch_peak[cur_ch] = float(m_pk.group(1))
            m_rm = re.search(r"RMS level dB:\s*(-?\d+(?:\.\d+)?)", line)
            if m_rm and cur_ch not in ch_rms:
                ch_rms[cur_ch] = float(m_rm.group(1))

    if 1 not in ch_rms or 2 not in ch_rms:
        return None
    rms_l, rms_r = ch_rms[1], ch_rms[2]
    pk_l, pk_r = ch_peak.get(1, rms_l + 10.0), ch_peak.get(2, rms_r + 10.0)
    rms_diff = rms_l - rms_r
    pk_diff = abs(pk_l - pk_r)

    if abs(rms_diff) < DUAL_MIC_SPLIT_STEREO_ASYMMETRY_DB and pk_diff < 1.8:
        return None

    # Solo speaker on Dual Mic Mini: mute unused wind-exposed channel & center active channel
    if rms_diff >= DUAL_MIC_SOLO_ASYMMETRY_DB and rms_l >= -29.0:
        return "pan=stereo|c0=c0|c1=c0"
    if (-rms_diff) >= DUAL_MIC_SOLO_ASYMMETRY_DB and rms_r >= -29.0:
        return "pan=stereo|c0=c1|c1=c1"

    # Two-person split-track dialogue: center both transmitters in stereo (gently taming a wind-hotter channel)
    if rms_diff >= 3.5:
        return "pan=stereo|c0=0.60*c0+0.78*c1|c1=0.60*c0+0.78*c1"
    if (-rms_diff) >= 3.5:
        return "pan=stereo|c0=0.78*c0+0.60*c1|c1=0.78*c0+0.60*c1"
    return "pan=stereo|c0=0.707*c0+0.707*c1|c1=0.707*c0+0.707*c1"


def sanitize_outdoor_dialog_filter(raw_af: str, *, is_outdoor_wind: bool) -> str:
    """
    Sanitize `boosted_dialogs` custom/default FFmpeg audio filter chains:
      - Always strip hardcoded `afade=t=in:...` / `afade=t=out:...` micro-fades (`0.015–0.03s`) so smooth `0.35s`
        boundary fades control head/tail transitions without premature muting.
      - When `is_outdoor_wind=True` (`speed_mph >= 12`), upgrade any legacy `highpass=f=130`/`150`/`170`, weak
        `lowpass=f=7200`/`7500`, and mild `afftdn` stages to steep 4th-order 240 Hz Butterworth + `-3 dB` @ `340 Hz`
        wind-buffet scoop + `6200 Hz` air-turbulence roll-off + `20 dB` spectral wind denoiser
        (`highpass=f=240:poles=2,highpass=f=240:poles=2,equalizer=f=340:t=q:w=1.0:g=-3.0,lowpass=f=6200,afftdn=nr=20:nf=-30:tn=1`),
        and strip dynamic single-pass `loudnorm` so pure wind pauses are never AGC-boosted up to `-16 LUFS`.
    """
    tokens = [tok.strip() for tok in str(raw_af or "").split(",") if tok.strip()]
    cleaned: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low.startswith("afade="):
            continue
        if is_outdoor_wind and (
            low.startswith("highpass=")
            or low.startswith("loudnorm=")
            or low.startswith("lowpass=")
            or low.startswith("afftdn=")
            or low.startswith("equalizer=f=340:")
        ):
            continue
        cleaned.append(tok)

    if is_outdoor_wind:
        return ",".join([OUTDOOR_WIND_HPF_FILTER, OUTDOOR_WIND_CORE_CLEANUP, *cleaned])
    return ",".join(cleaned)


def _detect_speech_bursts_from_pcm(samples: _array.array[int], sr: int = 16000) -> list[tuple[float, float]]:
    """Detect active spoken bursts `[local_start_s, local_end_s]` from denoised 520–3400 Hz speech-formant 16 kHz mono PCM."""
    win = int(round(0.030 * sr))  # 30 ms
    hop = int(round(0.015 * sr))  # 15 ms
    if len(samples) < win * 3:
        return []
    rms_list: list[tuple[float, float]] = []
    for idx in range(0, len(samples) - win + 1, hop):
        c = samples[idx : idx + win]
        rms_v = math.sqrt(sum(int(x) * int(x) for x in c) / float(win))
        rms_list.append((idx / float(sr), rms_v))
    if not rms_list:
        return []

    vals = sorted(r for _, r in rms_list)
    p25 = max(60.0, vals[int(0.25 * (len(vals) - 1))])
    p90 = vals[int(0.90 * (len(vals) - 1))]
    if p90 < max(160.0, p25 * 1.35):
        return []

    thresh = max(180.0, p25 * 1.95, p25 + 0.30 * (p90 - p25))
    raw_active = [(t, t + 0.030) for t, r in rms_list if r >= thresh]
    if not raw_active:
        return []

    merged = merge_speech_windows(raw_active, min_gap_s=0.14)
    return [(round(a, 3), round(b, 3)) for a, b in merged if (b - a) >= 0.055]


_NON_LEXICAL_NOISE_TAG_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")
_WHISPER_NOISE_HALLUCINATIONS = (
    "blank_audio",
    "wind blowing",
    "dimatorzok",
    "субтитры",
    "продолжение следует",
    "подписывайтесь",
    "thanks for watching",
)


def _strip_whisper_token_to_lexical(raw_text: Any) -> str:
    """Strip Whisper bracketed/parenthesized/musical noise tags and return text only if it contains alphanumeric characters."""
    s = _NON_LEXICAL_NOISE_TAG_RE.sub(" ", str(raw_text or "")).strip()
    if not s or not any(ch.isalnum() for ch in s):
        return ""
    low = s.lower()
    if any(h in low for h in _WHISPER_NOISE_HALLUCINATIONS):
        return ""
    return s


def _normalize_explicit_word_windows(
    raw_words: Any,
    max_dur_s: float,
    *,
    cap_single_word_s: float | None = 0.75,
) -> list[tuple[float, float]]:
    if not isinstance(raw_words, (list, tuple)):
        return []
    out: list[tuple[float, float]] = []
    for item in raw_words:
        st_f: float | None = None
        ed_f: float | None = None
        is_single_word_dict = False
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            st_f, ed_f = float(item[0]), float(item[1])
        elif isinstance(item, dict):
            if "text" in item:
                lex_txt = _strip_whisper_token_to_lexical(item.get("text"))
                if not lex_txt:
                    continue
                is_single_word_dict = len(lex_txt.split()) <= 1
            st_raw = item.get("start_s", item.get("start", item.get("t0")))
            ed_raw = item.get("end_s", item.get("end", item.get("t1")))
            if st_raw is None and isinstance(item.get("offsets"), dict):
                off = item["offsets"]
                if off.get("from") is not None:
                    st_raw = float(off["from"]) / 1000.0
                if off.get("to") is not None:
                    ed_raw = float(off["to"]) / 1000.0
            if st_raw is not None:
                st_f = float(st_raw)
                ed_f = float(ed_raw) if ed_raw is not None else st_f + 0.25
        if st_f is not None and ed_f is not None:
            c0 = max(0.0, min(max_dur_s, st_f))
            c1 = max(c0, min(max_dur_s, ed_f))
            if is_single_word_dict and cap_single_word_s is not None and (c1 - c0) > float(cap_single_word_s):
                c1 = min(max_dur_s, c0 + float(cap_single_word_s))
            if c1 - c0 >= 0.02:
                out.append((round(c0, 3), round(c1, 3)))
    return sorted(out)


def detect_stem_word_windows(
    src_path: Path,
    src_in: float,
    dur: float,
    *,
    explicit_words: Any = None,
    proj_dir: Path | None = None,
    raw_dir: Path | None = None,
    run_whisper: bool = True,
) -> list[tuple[float, float]]:
    """
    Detect local `[word_start_s, word_end_s]` timestamps inside `[src_in, src_in + dur]` for `-12 dB`
    inter-phrase wind attenuation:
      1. Uses `explicit_words` (`bd["word_timestamps"]` / `bd["whisper_words"]`) directly when supplied
         (stripping punctuation/noise tokens and capping single-word `-sow` stretches to `<= 0.75s`).
      2. Queries cached (`.whisper_stem_words_v2_cache.json`) or live `whisper-cli -ml 1 -sow -oj` lexical
         word timestamps tightened against denoised `520–3400 Hz` speech-formant bursts so punctuation tokens,
         boundary wind phantoms, and stretched Whisper decoder tokens never bridge multi-second wind-roar gaps.
      3. Falls back deterministically to denoised `520–3400 Hz` speech-formant bursts when `whisper-cli` is unavailable.
    """
    if explicit_words is not None:
        return _normalize_explicit_word_windows(explicit_words, max_dur_s=dur, cap_single_word_s=0.75)
    if not src_path.exists() or dur <= 0.1:
        return []

    # Purge any stale v1 cache files that previously retained punctuation/stretched contiguous spans
    for cand_dir, old_name in (
        (Path(proj_dir) / "overlays" if proj_dir is not None else None, ".whisper_stem_words_cache.json"),
        (Path(raw_dir) / ".proxies" if raw_dir is not None else None, "whisper_stem_words_cache.json"),
    ):
        if cand_dir is not None and (cand_dir / old_name).exists():
            try:
                (cand_dir / old_name).unlink(missing_ok=True)
            except Exception:
                pass

    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    pcm_res = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-vn",
            "-i",
            str(src_path),
            "-af",
            (
                f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
                "highpass=f=520:poles=2,highpass=f=520:poles=2,lowpass=f=3400,afftdn=nr=20:nf=-30:tn=1"
            ),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    acoustic_bursts: list[tuple[float, float]] = []
    if pcm_res.returncode == 0 and len(pcm_res.stdout) >= 1600:
        samples = _array.array("h", pcm_res.stdout)
        acoustic_bursts = _detect_speech_bursts_from_pcm(samples, sr=16000)

    cache_key = f"v2:{src_path.name}:{src_in:.2f}:{dur:.2f}"
    cache_file: Path | None = None
    if proj_dir is not None:
        ov_dir = Path(proj_dir) / "overlays"
        if ov_dir.exists():
            cache_file = ov_dir / WHISPER_STEM_WORDS_CACHE_FILENAME
    elif raw_dir is not None and (Path(raw_dir) / ".proxies").exists():
        cache_file = Path(raw_dir) / ".proxies" / "whisper_stem_words_v2_cache.json"

    raw_whisper_spans: list[tuple[float, float]] | None = None
    cache_data: dict[str, Any] = {}
    if cache_file is not None and cache_file.exists():
        try:
            cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cache_data, dict) and cache_key in cache_data:
                return _normalize_explicit_word_windows(cache_data[cache_key], max_dur_s=dur, cap_single_word_s=0.75)
        except Exception:
            cache_data = {}

    if run_whisper:
        whisper_bin = shutil.which("whisper-cli") or find_binary("whisper-cli", required=False)
        if whisper_bin and _DEFAULT_WHISPER_MODEL.exists():
            try:
                with tempfile.TemporaryDirectory(prefix="agvs_wstem_") as td:
                    td_p = Path(td)
                    slice_wav = td_p / "stem_16k.wav"
                    out_pref = td_p / "words"
                    w_ff = subprocess.run(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-v",
                            "error",
                            "-vn",
                            "-i",
                            str(src_path),
                            "-af",
                            f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS",
                            "-ac",
                            "1",
                            "-ar",
                            "16000",
                            "-c:a",
                            "pcm_s16le",
                            str(slice_wav),
                        ],
                        capture_output=True,
                        check=False,
                    )
                    if w_ff.returncode == 0 and slice_wav.exists():
                        subprocess.run(
                            [
                                whisper_bin,
                                "-m",
                                str(_DEFAULT_WHISPER_MODEL),
                                "-f",
                                str(slice_wav),
                                "-l",
                                "auto",
                                "-ml",
                                "1",
                                "-sow",
                                "-oj",
                                "-of",
                                str(out_pref),
                                "-np",
                            ],
                            capture_output=True,
                            check=False,
                        )
                        j_out = Path(f"{out_pref}.json")
                        if j_out.exists():
                            raw_j = json.loads(j_out.read_text(encoding="utf-8", errors="replace"))
                            # Keep un-capped lexical spans first so acoustic_bursts can locate words spoken near the end of a stretched span!
                            raw_whisper_spans = _normalize_explicit_word_windows(
                                raw_j.get("transcription", []),
                                max_dur_s=dur,
                                cap_single_word_s=None,
                            )
            except Exception:
                raw_whisper_spans = None

    final_words: list[tuple[float, float]]
    if raw_whisper_spans:
        if not acoustic_bursts:
            final_words = [
                (ws, round(min(we, ws + 0.75), 3))
                for ws, we in raw_whisper_spans
                if min(we, ws + 0.75) - ws >= 0.02
            ]
        else:
            first_ac_st = acoustic_bursts[0][0]
            last_ac_ed = acoustic_bursts[-1][1]
            tightened: list[tuple[float, float]] = []
            for ws, we in raw_whisper_spans:
                sub_hits = [
                    (round(max(ws, ba), 3), round(min(we, bb), 3))
                    for ba, bb in acoustic_bursts
                    if min(we + 0.06, bb) - max(ws - 0.06, ba) >= 0.04 and min(we, bb) > max(ws, ba)
                ]
                if sub_hits:
                    # Cap any single-word acoustic burst match that drifted across a wind gust
                    for ha, hb in sub_hits:
                        if (hb - ha) > 0.90 and (we - ws) > 0.90:
                            tightened.append((ha, round(ha + 0.75, 3)))
                        else:
                            tightened.append((ha, hb))
                else:
                    # Drop leading/trailing boundary wind phantoms or stretched (>0.38s) unvoiced pause-drift tokens
                    if ws <= 0.20 and first_ac_st > we + 0.12:
                        continue
                    if we >= dur - 0.20 and last_ac_ed < ws - 0.12:
                        continue
                    if (we - ws) <= 0.35:
                        tightened.append((ws, we))
            final_words = sorted(tightened) if tightened else list(acoustic_bursts)
    else:
        final_words = list(acoustic_bursts)

    if cache_file is not None and raw_whisper_spans is not None:
        cache_data[cache_key] = [[round(a, 3), round(b, 3)] for a, b in final_words]
        try:
            cache_file.write_text(json.dumps(cache_data, indent=2), encoding="utf-8")
        except Exception:
            pass

    return final_words


def build_inter_word_wind_attenuation_expr(
    word_windows: list[tuple[float, float]] | list[dict[str, Any]],
    total_dur_s: float,
    *,
    atten_db: float = OUTDOOR_WIND_INTER_WORD_ATTEN_DB,
    pre_attack_s: float = OUTDOOR_WIND_PRE_WORD_ATTACK_S,
    post_decay_s: float = OUTDOOR_WIND_POST_WORD_DECAY_S,
    ramp_s: float = 0.18,
) -> tuple[str, list[tuple[float, float]]]:
    """
    Build a smooth FFmpeg `volume` downward-expansion expression that holds `1.0` (`0 dB`) across active
    speech words (`[w_start - 0.25s, w_end + 0.45s]`) and drops inter-phrase wind-roar valleys by `-10 dB`.
    Returns `(ffmpeg_volume_expr, merged_speech_plateaus)`.
    """
    dur = max(0.05, float(total_dur_s))
    norm_words = _normalize_explicit_word_windows(word_windows, max_dur_s=dur)
    floor_lin = round(10.0 ** (-abs(float(atten_db)) / 20.0), 4)
    if not norm_words:
        return f"{floor_lin}", []

    expanded = [
        (round(max(0.0, ws - float(pre_attack_s)), 3), round(min(dur, we + float(post_decay_s)), 3))
        for ws, we in norm_words
        if we > ws
    ]
    plateaus = merge_speech_windows(expanded, min_gap_s=0.10)
    if not plateaus:
        return f"{floor_lin}", []
    if len(plateaus) == 1 and plateaus[0][0] <= 0.02 and plateaus[0][1] >= dur - 0.02:
        return "1.0", plateaus

    ramp = max(0.04, float(ramp_s))
    terms: list[str] = []
    for st, ed in plateaus:
        a1 = round(st, 3)
        b0 = round(ed, 3)
        a0 = max(0.0, round(a1 - ramp, 3))
        b1 = min(round(dur, 3), round(b0 + ramp, 3))

        if a1 <= 0.01 and b0 >= dur - 0.01:
            terms.append("1.0")
            continue

        parts_expr = f"{floor_lin}"
        if b1 > b0 + 0.01 and b0 < dur - 0.01:
            dn_span = max(0.02, round(b1 - b0, 3))
            parts_expr = (
                f"if(between(t,{b0:.3f},{b1:.3f}),"
                f"1.0-(1.0-{floor_lin})*(t-{b0:.3f})/{dn_span:.3f},{parts_expr})"
            )
        parts_expr = f"if(between(t,{a1:.3f},{b0:.3f}),1.0,{parts_expr})"
        if a1 > a0 + 0.01 and a1 > 0.01:
            up_span = max(0.02, round(a1 - a0, 3))
            parts_expr = (
                f"if(between(t,{a0:.3f},{a1:.3f}),"
                f"{floor_lin}+(1.0-{floor_lin})*(t-{a0:.3f})/{up_span:.3f},{parts_expr})"
            )
        terms.append(parts_expr)

    return _reduce_balanced_fn(terms, "max"), plateaus


def measure_speech_gated_lufs(
    src_path: Path,
    src_in: float,
    dur: float,
    core_af: str,
    speech_plateaus: list[tuple[float, float]],
) -> float:
    """
    Measure integrated EBU R128 loudness (`LUFS`) strictly across active `speech_plateaus` so pure
    wind-roar pauses are never boosted up to `-16 LUFS`! Falls back to speech-gated `volumedetect`
    `mean_volume` on sub-450ms utterances.
    """
    if not src_path.exists() or dur <= 0.05:
        return -16.0
    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    valid_spans = [(max(0.0, s), min(dur, e)) for s, e in speech_plateaus if min(dur, e) - max(0.0, s) >= 0.05]
    select_part = ""
    if valid_spans:
        sel_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in valid_spans)
        select_part = f"aselect='{sel_expr}',asetpts=N/SR/TB,"
    af_chain = (
        f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
        f"{core_af},{select_part}ebur128,volumedetect"
    )
    try:
        out = subprocess.check_output(
            [ffmpeg_bin, "-vn", "-i", str(src_path), "-af", af_chain, "-f", "null", "-"],
            stderr=subprocess.STDOUT,
        ).decode("utf-8", errors="replace")
        summary_lines = [ln.strip() for ln in out.splitlines() if "I:" in ln and "LUFS" in ln]
        if summary_lines:
            lufs_val = float(summary_lines[-1].split("I:")[1].split("LUFS")[0].strip())
            if -65.0 < lufs_val <= 0.0:
                return lufs_val
        for line in out.splitlines():
            if "mean_volume:" in line:
                mv = float(line.split("mean_volume:")[1].split("dB")[0].strip())
                if -65.0 < mv <= 0.0:
                    return mv
    except Exception:
        pass
    return -16.0


def audit_tts_vocal_fry_tail(
    wav_path: Path,
    *,
    min_f0_hz: float = TTS_VOCAL_FRY_MIN_F0_HZ,
    max_tail_rms_drop_db: float = 10.5,
) -> dict[str, Any]:
    """
    Deterministic acoustic tail auditor for synthesized TTS WAV takes (`< 2 ms` pure-Python PCM path).
    Inspects the final ~25% (`0.6–1.5s`) of active speech relative to the utterance body for:
      1. `low_f0_tail`: Fundamental pitch / subharmonic period-doubling creak dropping below `min_f0_hz` (`68 Hz`).
      2. `rms_collapse_tail`: Active speech tail collapsing by `> max_tail_rms_drop_db` (`10.5 dB`) relative to body.
      3. `aperiodic_glottal_creak`: Sparse impulsive glottal fry clicks (`crest >= 5.2`, low periodicity, `>= 6 dB` drop).
    """
    default_ok = {
        "passed": True,
        "has_vocal_fry": False,
        "reasons": [],
        "active_dur_s": 0.0,
        "body_median_f0_hz": 0.0,
        "tail_median_f0_hz": 0.0,
        "tail_low_f0_ratio": 0.0,
        "tail_rms_drop_db": 0.0,
    }
    if not wav_path.exists():
        return default_ok

    samples: _array.array[int] | None = None
    sr = 24000
    try:
        if wav_path.stat().st_size < 1024:
            return default_ok
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            nframes = wf.getnframes()
            if sw == 2 and nframes > 0 and sr >= 8000:
                raw_bytes = wf.readframes(nframes)
                arr = _array.array("h", raw_bytes)
                samples = _array.array("h", arr[::nch]) if nch > 1 else arr
    except Exception:
        samples = None

    if samples is None:
        ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
        res = subprocess.run(
            [ffmpeg_bin, "-v", "error", "-i", str(wav_path), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
            capture_output=True,
            check=False,
        )
        if res.returncode != 0 or len(res.stdout) < 3200:
            return default_ok
        samples = _array.array("h", res.stdout)
        sr = 16000

    total_dur_s = len(samples) / float(max(1, sr))
    if total_dur_s < 0.85:
        return default_ok

    from operator import mul as _mul

    step_ds = max(1, sr // 4000)
    ds = [float(samples[i]) for i in range(0, len(samples), step_ds)]
    esr = sr / float(step_ds)
    win = max(48, int(round(0.045 * esr)))
    hop = max(20, int(round(0.020 * esr)))
    if len(ds) < win * 6:
        return default_ok

    raw_frames: list[tuple[float, float, float]] = []
    for idx in range(0, len(ds) - win + 1, hop):
        c = ds[idx : idx + win]
        rms = math.sqrt(sum(map(_mul, c, c)) / float(win))
        pk = max(-min(c), max(c))
        raw_frames.append((idx / esr, rms, pk))

    non_zero_rms = sorted(f[1] for f in raw_frames if f[1] > 40.0)
    if len(non_zero_rms) < 12:
        return default_ok

    p85_rms = non_zero_rms[min(len(non_zero_rms) - 1, int(0.85 * (len(non_zero_rms) - 1)))]
    if p85_rms < 250.0:
        return default_ok

    # Trim leading & trailing digital silence (< -27 dB below p85 body level, floor ~ -45 dBFS)
    # while keeping collapsed -11..-24 dB vocal-fry tails inside the active utterance span!
    silence_gate = max(140.0, 0.042 * p85_rms)
    active_indices = [i for i, f in enumerate(raw_frames) if f[1] >= silence_gate]
    if len(active_indices) < 12:
        return default_ok

    first_act = active_indices[0]
    last_act = active_indices[-1]
    utterance_frames = raw_frames[first_act : last_act + 1]
    active_dur_s = (utterance_frames[-1][0] - utterance_frames[0][0]) + 0.045
    if active_dur_s < 0.85 or len(utterance_frames) < 12:
        return default_ok

    tail_span_s = min(1.50, max(0.60, 0.25 * active_dur_s))
    tail_cutoff_t = utterance_frames[-1][0] + 0.045 - tail_span_s
    body_indices = [first_act + i for i, f in enumerate(utterance_frames) if f[0] < tail_cutoff_t]
    tail_indices = [first_act + i for i, f in enumerate(utterance_frames) if f[0] >= tail_cutoff_t]
    if len(body_indices) < 6 or len(tail_indices) < 5:
        return default_ok

    # Exclude internal silence pauses inside body/tail when comparing voiced energy & pitch
    voiced_gate = max(140.0, 0.042 * p85_rms)
    body_voiced = [i for i in body_indices if raw_frames[i][1] >= voiced_gate]
    tail_voiced = [i for i in tail_indices if raw_frames[i][1] >= voiced_gate]
    if len(body_voiced) < 4 or len(tail_voiced) < 4:
        return default_ok

    body_mean_rms = sum(raw_frames[i][1] for i in body_voiced) / float(len(body_voiced))
    tail_mean_rms = sum(raw_frames[i][1] for i in tail_voiced) / float(len(tail_voiced))
    tail_rms_drop_db = 20.0 * math.log10(max(1.0, tail_mean_rms) / max(1.0, body_mean_rms))

    min_lag = max(2, int(esr / 280.0))
    max_lag = min(win - 2, int(esr / 35.0))

    def _estimate_frame_f0_and_corr(frame_idx: int) -> tuple[float, float, float]:
        start_s_idx = frame_idx * hop
        c = ds[start_s_idx : start_s_idx + win]
        rms_v = raw_frames[frame_idx][1]
        crest = raw_frames[frame_idx][2] / max(1.0, rms_v)
        psq = [0.0] * (win + 1)
        acc = 0.0
        for idx_s, v_s in enumerate(c, 1):
            acc += v_s * v_s
            psq[idx_s] = acc
        corrs: dict[int, float] = {}
        for lag in range(min_lag, max_lag + 1):
            n_cmp = win - lag
            e1 = psq[n_cmp]
            e2 = psq[win] - psq[lag]
            denom = math.sqrt(e1 * e2) + 1e-9
            corrs[lag] = sum(map(_mul, c[:n_cmp], c[lag:])) / denom
        if not corrs:
            return 0.0, 0.0, crest
        gmax = max(corrs.values())
        if gmax < 0.38:
            return 0.0, gmax, crest
        chosen_lag = max(corrs, key=corrs.get)  # type: ignore[arg-type]
        for lag in range(min_lag + 1, max_lag):
            if corrs[lag] >= corrs[lag - 1] and corrs[lag] >= corrs[lag + 1] and corrs[lag] >= 0.85 * gmax:
                chosen_lag = lag
                break
        return esr / float(chosen_lag), gmax, crest

    body_pitch_gate = max(200.0, 0.08 * p85_rms)
    body_stride = 2 if len(body_voiced) > 24 else 1
    body_f0s = sorted(
        f0
        for i in body_voiced[::body_stride]
        if raw_frames[i][1] >= body_pitch_gate
        for f0, _c, _cr in (_estimate_frame_f0_and_corr(i),)
        if f0 > 0.0
    )
    tail_metrics = [_estimate_frame_f0_and_corr(i) for i in tail_voiced]
    tail_f0s = sorted(m[0] for m in tail_metrics if m[0] > 0.0)
    tail_mean_corr = sum(m[1] for m in tail_metrics) / float(len(tail_metrics))
    tail_mean_crest = sum(m[2] for m in tail_metrics) / float(len(tail_metrics))

    body_med_f0 = body_f0s[len(body_f0s) // 2] if body_f0s else 0.0
    tail_med_f0 = tail_f0s[len(tail_f0s) // 2] if tail_f0s else 0.0
    tail_low_count = sum(1 for f0 in tail_f0s if 0.0 < f0 < float(min_f0_hz))
    tail_low_ratio = tail_low_count / float(max(1, len(tail_f0s)))

    reasons: list[str] = []
    if len(tail_f0s) >= 4:
        if tail_med_f0 > 0.0 and tail_med_f0 < float(min_f0_hz):
            reasons.append("low_f0_tail")
        elif tail_low_ratio >= 0.30 and (body_med_f0 <= 0.0 or body_med_f0 >= float(min_f0_hz) + 8.0):
            reasons.append("low_f0_tail")

    if tail_rms_drop_db <= -abs(float(max_tail_rms_drop_db)):
        reasons.append("rms_collapse_tail")

    if tail_mean_crest >= 5.2 and tail_rms_drop_db <= -6.0 and tail_mean_corr < 0.58:
        reasons.append("aperiodic_glottal_creak")

    has_fry = len(reasons) > 0
    return {
        "passed": not has_fry,
        "has_vocal_fry": has_fry,
        "reasons": reasons,
        "active_dur_s": round(active_dur_s, 3),
        "body_median_f0_hz": round(body_med_f0, 1),
        "tail_median_f0_hz": round(tail_med_f0, 1),
        "tail_low_f0_ratio": round(tail_low_ratio, 3),
        "tail_rms_drop_db": round(tail_rms_drop_db, 2),
    }


def prepare_boosted_dialog_stems(
    proj_dir: Path,
    raw_dir: Path,
    boosted_dialogs: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]] | None = None,
    manifest: dict[str, Any] | None = None,
) -> None:
    """
    Extract sample-accurate boosted live dialogue stems normalized to -16 LUFS with:
      - Head & tail mid-sentence cutoff protection
      - Outdoor wind-roar taming (`speed_mph >= 12`): 4th-order 240 Hz Butterworth HPF
        (`highpass=f=240:poles=2,highpass=f=240:poles=2`), `-10 dB` inter-word wind downward expansion
        preserving `0.25s` pre-word attack & `0.45s` post-word decay, speech-gated `-16 LUFS` calibration,
        and smooth `0.35s` head/tail fades (`afade=t=in:d=0.35` / `afade=t=out:d=0.35`).
    """
    if not boosted_dialogs:
        return
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    default_af = (
        "highpass=f=170,highpass=f=170,lowpass=f=5800,"
        "afftdn=nr=15:nf=-38:tn=1,"
        "acompressor=threshold=-24dB:ratio=2.5:attack=12:release=220:makeup=6dB,"
        "loudnorm=I=-16:TP=-1.5:LRA=9"
    )
    eff_cuts = cuts_spec
    if eff_cuts is None and (proj_dir / "timeline_spec.json").exists():
        try:
            eff_cuts = json.loads((proj_dir / "timeline_spec.json").read_text(encoding="utf-8")).get("cuts")
        except Exception:
            eff_cuts = None
    cuts_by_num = {int(c["cut_num"]): c for c in (eff_cuts or []) if isinstance(c, dict) and "cut_num" in c}
    eff_manifest = manifest if isinstance(manifest, dict) else _load_project_manifest_if_available(proj_dir, raw_dir)

    import concurrent.futures

    def _build_one_stem(bd: dict[str, Any]) -> None:
        if bd.get("stem_only", False) or not bd.get("source"):
            return
        src = raw_dir / bd["source"]
        dst = resolve_project_scratch_file(proj_dir, bd["stem_file"], for_write=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src_in = float(bd.get("src_in", 0.0))
        requested_dur = float(bd.get("stem_dur", bd["dur"]))
        cut_num_raw = bd.get("cut_num", "?")
        cut_meta = cuts_by_num.get(int(cut_num_raw)) if str(cut_num_raw).isdigit() else None

        if bd.get("protect_speech_head", True):
            _audit_speech_head_and_modulation(
                src,
                src_in,
                requested_dur,
                cut_num=cut_num_raw,
                stem_file=str(bd.get("stem_file", "")),
            )
        dur = (
            _auto_extend_clipped_speech_tail(src, src_in, requested_dur)
            if "stem_dur" not in bd and bd.get("protect_speech_tail", True)
            else requested_dur
        )
        bd["_effective_stem_dur"] = dur

        speed_mph = resolve_cut_speed_mph(
            bd,
            cut_meta=cut_meta,
            manifest=eff_manifest,
            proj_dir=proj_dir,
            raw_dir=raw_dir,
        )
        is_outdoor_wind = speed_mph >= OUTDOOR_WIND_SPEED_MPH_THRESHOLD
        bd["_resolved_speed_mph"] = round(speed_mph, 2)
        bd["_outdoor_wind_dsp"] = is_outdoor_wind

        raw_af = str(bd.get("filter") or default_af)
        if "pan=" not in raw_af.lower() and Path(str(src)).name.upper().startswith("DJI_"):
            auto_pan = detect_dual_mic_channel_pan_filter(
                Path(src),
                start_s=src_in,
                dur_s=dur,
                ffmpeg_bin=ffmpeg_bin,
            )
            if auto_pan:
                raw_af = f"{raw_af},{auto_pan}" if raw_af else auto_pan
                bd["_auto_dual_mic_pan"] = auto_pan
        clean_af = sanitize_outdoor_dialog_filter(raw_af, is_outdoor_wind=is_outdoor_wind)
        fade_d = round(min(A1_BOUNDARY_FADE_S, max(0.05, dur * 0.35)), 2)
        fout_st = max(0.0, dur - fade_d)

        if is_outdoor_wind:
            word_wins = detect_stem_word_windows(
                src,
                src_in,
                dur,
                explicit_words=bd.get("word_timestamps") or bd.get("whisper_words"),
                proj_dir=proj_dir,
                raw_dir=raw_dir,
                run_whisper=bool(bd.get("run_whisper", True)),
            )
            wind_expr, speech_plateaus = build_inter_word_wind_attenuation_expr(
                word_wins,
                dur,
                atten_db=float(bd.get("wind_atten_db", OUTDOOR_WIND_INTER_WORD_ATTEN_DB)),
                pre_attack_s=OUTDOOR_WIND_PRE_WORD_ATTACK_S,
                post_decay_s=OUTDOOR_WIND_POST_WORD_DECAY_S,
            )
            speech_lufs = measure_speech_gated_lufs(src, src_in, dur, clean_af, speech_plateaus)
            speech_gain_db = round(max(-14.0, min(18.0, -16.0 - speech_lufs)), 2)
            chain = (
                f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
                f"{clean_af},"
                f"volume='{wind_expr}':eval=frame,"
                f"volume={speech_gain_db:.2f}dB,"
                f"alimiter=limit=0.8414:level=false:attack=3:release=50,"
                f"afade=t=in:d={fade_d:.2f}:curve=qsin,"
                f"afade=t=out:d={fade_d:.2f}:st={fout_st:.3f}:curve=qsin"
            )
        else:
            chain = (
                f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
                f"{clean_af},"
                f"afade=t=in:d={fade_d:.2f}:curve=qsin,"
                f"afade=t=out:d={fade_d:.2f}:st={fout_st:.3f}:curve=qsin"
            )

        import os

        from agvs_core.config import apply_background_media_qos, get_ffmpeg_threads_per_worker

        bd["_applied_filter_chain"] = chain
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-threads", str(get_ffmpeg_threads_per_worker()),
                "-i", str(src),
                "-vn",
                "-filter:a", chain,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(dst),
            ],
            check=True,
            capture_output=True,
            preexec_fn=apply_background_media_qos if os.name == "posix" else None,
        )

    active_bds = [bd for bd in boosted_dialogs if not bd.get("stem_only", False) and bd.get("source")]
    if len(active_bds) <= 1:
        for bd in active_bds:
            _build_one_stem(bd)
    else:
        from agvs_core.config import get_local_media_workers

        with concurrent.futures.ThreadPoolExecutor(max_workers=get_local_media_workers(len(active_bds))) as ex:
            futs = [ex.submit(_build_one_stem, bd) for bd in active_bds]
            for fut in concurrent.futures.as_completed(futs):
                fut.result()


def build_broadcast_audio_mixes(
    proj_dir: Path,
    raw_dir: Path,
    overlays_dir: Path,
    bgm_track: Path,
    total_dur: float,
    cuts_spec: list[dict[str, Any]],
    boosted_dialogs: list[dict[str, Any]],
    sfx_cues: list[dict[str, Any]],
    vo_cues: list[dict[str, Any]],
    bgm_tracks_spec: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    languages: tuple[str, ...] = ("en", "ru"),
    bgm_in_s: float = 0.0,
    bgm_duck_db: float | None = None,
    total_v1_dur_s: float | None = None,
    a1_crossfade_s: float = A1_BOUNDARY_FADE_S,
) -> float:
    """
    Build sample-accurate 4-track broadcast audio masters (`full_audio_{lang}.m4a`) strictly clamped to `total_v1_dur_s`:
    - A1 camera audio + boosted live dialogue stems with smooth `0.35s` head/tail fades & `0.35s` J/L crossfades
    - A2 BGM calibrated via 180 Hz midrange RMS + keyframed 11.5 dB speech ducking (`2.5s` merge gap) + `-2.0 dB` @ `2.2 kHz` rock VO dip
    - A3 peak-aligned SFX cues
    - A4 single-pass Studio-Dry narration cues (gracefully handling 0-VO or 0-video slideshows)
    """
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    studio_root = get_studio_root()
    bd_by_cut = {int(bd["cut_num"]): bd for bd in boosted_dialogs}
    eff_manifest = _load_project_manifest_if_available(proj_dir, raw_dir)

    v1_sum_s = round(sum(float(c["dur"]) for c in cuts_spec), 6) if cuts_spec else float(total_dur)
    eff_total_dur = max(
        0.05,
        float(total_v1_dur_s)
        if total_v1_dur_s is not None
        else (min(float(total_dur), v1_sum_s) if cuts_spec else float(total_dur)),
    )
    xf_s = max(0.05, float(a1_crossfade_s))
    half_xf_s = 0.5 * xf_s

    cam_inputs: list[str] = []
    cam_filter_parts: list[str] = []
    cam_labels: list[str] = []
    dialog_windows: list[tuple[float, float]] = []
    curr_t = 0.0
    input_idx = 0
    prev_ambient_post_gain_db: float | None = None

    for cut_idx, cut in enumerate(cuts_spec):
        if curr_t >= eff_total_dur - 1e-4:
            break
        cut_num = int(cut["cut_num"])
        dur = min(float(cut["dur"]), max(0.0, eff_total_dur - curr_t))
        if dur <= 1e-4:
            continue

        nxt_cut = cuts_spec[cut_idx + 1] if cut_idx + 1 < len(cuts_spec) else None
        nxt_is_boosted = bool(nxt_cut and int(nxt_cut["cut_num"]) in bd_by_cut)

        if cut_num in bd_by_cut:
            prev_ambient_post_gain_db = None
            bd = bd_by_cut[cut_num]
            stem_p = resolve_project_scratch_file(proj_dir, bd["stem_file"])
            gain_db = float(bd.get("mix_gain_db", 0.0))
            stem_in = float(bd.get("stem_in", 0.0))
            stem_avail = (
                max(0.05, get_audio_duration(stem_p) - stem_in)
                if stem_p.exists()
                else float(bd.get("_effective_stem_dur", bd.get("stem_dur", dur)))
            )
            max_span = dur if nxt_is_boosted else max(dur, stem_avail)
            eff_dlg_dur = min(max_span, max(0.05, eff_total_dur - curr_t))
            fade_d = round(min(xf_s, max(0.05, eff_dlg_dur * 0.35)), 2)
            fout_st = max(0.0, eff_dlg_dur - fade_d)
            already_faded = bool("_applied_filter_chain" in bd and abs(eff_dlg_dur - stem_avail) <= 0.04 and stem_in <= 0.01)
            fade_clause = (
                ""
                if already_faded
                else f"afade=t=in:d={fade_d:.2f}:curve=qsin,afade=t=out:d={fade_d:.2f}:st={fout_st:.3f}:curve=qsin,"
            )
            cam_inputs.extend(["-i", str(stem_p)])
            cam_filter_parts.append(
                f"[{input_idx}:a]volume={gain_db:.1f}dB,atrim=start={stem_in:.3f}:duration={eff_dlg_dur:.3f},asetpts=PTS-STARTPTS,"
                f"{fade_clause}"
                f"adelay={int(round(curr_t * 1000))}|{int(round(curr_t * 1000))},apad=whole_dur={eff_total_dur:.6f}s[c{cut_num}]"
            )
            cam_labels.append(f"[c{cut_num}]")
            if bd.get("duck_bgm", True):
                if "duck_start_offset_s" in bd or "duck_end_offset_s" in bd:
                    duck_off = max(0.0, float(bd.get("duck_start_offset_s", 0.0)))
                    duck_end = min(eff_dlg_dur, float(bd["duck_end_offset_s"])) if "duck_end_offset_s" in bd else eff_dlg_dur
                    if curr_t + duck_off < curr_t + duck_end:
                        dialog_windows.append((curr_t + duck_off, curr_t + duck_end))
                else:
                    dialog_windows.extend(
                        detect_stem_speech_subwindows(stem_p, cut_start_s=curr_t, stem_in_s=stem_in, dur_s=eff_dlg_dur)
                    )
            input_idx += 1
        elif (
            cut.get("is_still", False)
            or cut.get("silent_camera_audio", False)
            or (str(cut.get("source", "")).startswith("bookend_") and not cut.get("allow_bookend_audio", False))
        ):
            prev_ambient_post_gain_db = None
            curr_t += dur
            continue
        else:
            src = cut["source"]
            src_in = float(cut.get("src_in", 0.0))
            p = overlays_dir / src if (overlays_dir / src).exists() else raw_dir / src
            gain_val = float(cut.get("a1_gain") if cut.get("a1_gain") is not None else -14.0)
            if gain_val <= -58.0:
                prev_ambient_post_gain_db = None
                curr_t += dur
                continue

            cut_spd = resolve_cut_speed_mph(cut, manifest=eff_manifest, proj_dir=proj_dir, raw_dir=raw_dir)
            hpf_stage = OUTDOOR_WIND_HPF_FILTER if cut_spd >= OUTDOOR_WIND_SPEED_MPH_THRESHOLD else "highpass=f=90"

            # Smooth inter-camera ambient wind floor discrepancies across consecutive ambient cuts (e.g. DJI <-> Rover)
            if p.exists() and -50.0 < gain_val <= -18.0:
                try:
                    c_stats = measure_volume_stats(
                        p,
                        highpass_hz=240 if cut_spd >= OUTDOOR_WIND_SPEED_MPH_THRESHOLD else None,
                        start_s=src_in,
                        dur_s=min(dur, 6.0),
                    )
                    est_post_db = c_stats["mean_volume"] + gain_val
                    if prev_ambient_post_gain_db is not None and abs(est_post_db - prev_ambient_post_gain_db) > 6.0:
                        target_post_db = (
                            min(-34.0, prev_ambient_post_gain_db - 4.0)
                            if est_post_db < prev_ambient_post_gain_db
                            else prev_ambient_post_gain_db + 4.0
                        )
                        adj_db = max(-8.0, min(10.0, target_post_db - est_post_db))
                        gain_val = round(gain_val + adj_db, 1)
                        est_post_db = c_stats["mean_volume"] + gain_val
                    prev_ambient_post_gain_db = est_post_db
                except Exception:
                    pass

            # Centered 0.35s J/L crossfade pre-roll & post-roll handles across adjacent A1 cut boundaries
            pre_s = min(half_xf_s, src_in, curr_t) if cut_idx > 0 else 0.0
            post_s = min(half_xf_s, max(0.0, eff_total_dur - (curr_t + dur))) if nxt_cut is not None else 0.0
            adj_src_in = max(0.0, src_in - pre_s)
            adj_timeline_start = max(0.0, curr_t - pre_s)
            adj_span_dur = min(dur + pre_s + post_s, max(0.05, eff_total_dur - adj_timeline_start))

            fast_seek = max(0.0, adj_src_in - 1.5)
            rel_in = adj_src_in - fast_seek
            fade_d = round(min(xf_s, max(0.05, adj_span_dur * 0.35)), 2)
            fout_st = max(0.0, adj_span_dur - fade_d)
            if fast_seek > 0.01:
                cam_inputs.extend(["-ss", f"{fast_seek:.3f}", "-t", f"{rel_in + adj_span_dur + 0.5:.3f}", "-i", str(p)])
            else:
                cam_inputs.extend(["-t", f"{rel_in + adj_span_dur + 0.5:.3f}", "-i", str(p)])
            cam_filter_parts.append(
                f"[{input_idx}:a]atrim=start={rel_in:.3f}:duration={adj_span_dur:.3f},asetpts=PTS-STARTPTS,"
                f"{hpf_stage},volume={gain_val:.1f}dB,"
                f"afade=t=in:d={fade_d:.2f}:curve=qsin,afade=t=out:d={fade_d:.2f}:st={fout_st:.3f}:curve=qsin,"
                f"adelay={int(round(adj_timeline_start * 1000))}|{int(round(adj_timeline_start * 1000))},"
                f"aresample=async=1:first_pts=0,apad=whole_dur={eff_total_dur:.6f}s[c{cut_num}]"
            )
            cam_labels.append(f"[c{cut_num}]")
            input_idx += 1
        curr_t += dur

    dur_arg = f"{eff_total_dur:.6f}"
    cam_stem = resolve_project_scratch_file(proj_dir, "camera_audio_master.wav", for_write=True)
    if input_idx > 0:
        cam_mix_inputs = "".join(cam_labels)
        cam_fc = (
            ";".join(cam_filter_parts)
            + f";{cam_mix_inputs}amix=inputs={input_idx}:duration=longest:dropout_transition=0:normalize=0,"
            f"atrim=0:{dur_arg},asetpts=PTS-STARTPTS[cam_master]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", *cam_inputs,
                "-filter_complex", cam_fc,
                "-map", "[cam_master]", "-t", dur_arg,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(cam_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        subprocess.run(
            [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", dur_arg, "-c:a", "pcm_s16le", str(cam_stem)],
            check=True,
            capture_output=True,
        )

    sfx_stem = resolve_project_scratch_file(proj_dir, "sfx_master.wav", for_write=True)
    valid_sfx = [
        sc
        for sc in sfx_cues
        if resolve_sfx_start_s(sc["file"], float(sc["start_s"]), align_peak=bool(sc.get("align_peak", False))) < eff_total_dur - 0.02
    ]
    if valid_sfx:
        sfx_inputs: list[str] = []
        sfx_parts: list[str] = []
        for idx, sc in enumerate(valid_sfx):
            p = studio_root / "03_Audio_Library" / "02_SFX" / sc["file"]
            sfx_inputs.extend(["-i", str(p)])
            sgain = float(sc.get("gain_db", -10.0))
            st_s = resolve_sfx_start_s(sc["file"], float(sc["start_s"]), align_peak=bool(sc.get("align_peak", False)))
            rem_sfx = max(0.02, eff_total_dur - st_s)
            sfx_parts.append(
                f"[{idx}:a]atrim=0:{rem_sfx:.6f},volume={sgain:.1f}dB,asetpts=PTS-STARTPTS,"
                f"adelay={int(round(st_s * 1000))}|{int(round(st_s * 1000))},aresample=async=1:first_pts=0,apad=whole_dur={dur_arg}s[sfx{idx}]"
            )
        sfx_mix = "".join(f"[sfx{i}]" for i in range(len(valid_sfx)))
        sfx_fc = (
            ";".join(sfx_parts)
            + f";{sfx_mix}amix=inputs={len(valid_sfx)}:duration=longest:dropout_transition=0:normalize=0,"
            f"atrim=0:{dur_arg},asetpts=PTS-STARTPTS[sfx_master]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", *sfx_inputs,
                "-filter_complex", sfx_fc,
                "-map", "[sfx_master]", "-t", dur_arg,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(sfx_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        subprocess.run(
            [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", dur_arg, "-c:a", "pcm_s16le", str(sfx_stem)],
            check=True,
            capture_output=True,
        )

    eff_top_src_in = max(
        0.0,
        float(
            (bgm_tracks_spec[0].get("bgm_in_s") if bgm_tracks_spec and isinstance(bgm_tracks_spec[0], dict) and "bgm_in_s" in bgm_tracks_spec[0] else bgm_in_s)
            or 0.0
        ),
    )
    eff_duck_arg = float(bgm_duck_db) if bgm_duck_db is not None else DEFAULT_BGM_DUCK_DB
    bgm_calib = calculate_bgm_gains(
        bgm_track,
        duck_amount_db=eff_duck_arg,
        start_s=eff_top_src_in,
        dur_s=eff_total_dur,
    )
    riding_gain_db = float(bgm_calib["riding_gain_db"])
    duck_amount_db = float(bgm_duck_db) if bgm_duck_db is not None else float(bgm_calib["swell_boost_db"])
    eq_filter = str(bgm_calib["eq_filter"])
    eq_prefix = f"{eq_filter}," if eq_filter else ""

    # Pre-render continuous (or multi-phase crossfaded) un-ducked BGM bed at riding_gain_db, strictly clamped to eff_total_dur
    bgm_bed_stem = resolve_project_scratch_file(proj_dir, "bgm_bed_master.wav", for_write=True)
    bgm_inst_bed_stem: Path | None = None
    clamped_bgm_specs: list[dict[str, Any]] = []
    if bgm_tracks_spec and len(bgm_tracks_spec) > 1:
        for b_item in bgm_tracks_spec:
            bst = max(0.0, float(b_item.get("start_s", 0.0)))
            bend = min(eff_total_dur, float(b_item.get("end_s", eff_total_dur)))
            if bend > bst + 0.05:
                clamped_bgm_specs.append({**b_item, "start_s": bst, "end_s": bend})

    if len(clamped_bgm_specs) > 1:
        b_inputs: list[str] = []
        b_parts: list[str] = []
        for b_idx, b_item in enumerate(clamped_bgm_specs):
            from agvs_core.config import resolve_bgm_track_path

            bp = resolve_bgm_track_path(b_item["file"], studio_root=studio_root)
            bst = float(b_item["start_s"])
            bed_end = float(b_item["end_s"])
            bdur = max(0.05, min(bed_end - bst, eff_total_dur - bst))
            b_src_in = max(0.0, float(b_item.get("bgm_in_s", 0.0) or 0.0))
            bc = calculate_bgm_gains(bp, duck_amount_db=eff_duck_arg, start_s=b_src_in, dur_s=bdur)
            bg_gain = float(bc["riding_gain_db"])
            beq = f"{bc['eq_filter']}," if bc["eq_filter"] else ""
            trim_prefix = f"atrim=start={b_src_in:.3f},asetpts=PTS-STARTPTS," if b_src_in > 0.001 else ""
            lift_pts = compute_bgm_dynamic_lift_curve(bp, src_in_s=b_src_in, seg_dur_s=bdur, riding_gain_db=bg_gain)
            lift_expr = build_dynamic_lift_volume_expr(lift_pts)
            lift_filter = f"volume='exp({lift_expr})':eval=frame," if lift_expr else ""
            prev_same = b_idx > 0 and str(clamped_bgm_specs[b_idx - 1].get("file")) == str(b_item.get("file"))
            next_same = (b_idx + 1 < len(clamped_bgm_specs)) and str(clamped_bgm_specs[b_idx + 1].get("file")) == str(b_item.get("file"))
            def_fin = 0.6 if b_idx == 0 else (0.35 if prev_same else 2.4)
            def_fout = 2.4 if b_idx == len(clamped_bgm_specs) - 1 else (0.35 if next_same else 3.0)
            req_fin = float(b_item["fade_in_s"]) if b_item.get("fade_in_s") is not None else def_fin
            req_fout = float(b_item["fade_out_s"]) if b_item.get("fade_out_s") is not None else def_fout
            fin = min(bdur * 0.45, max(0.02, req_fin))
            fout = min(bdur * 0.45, max(0.02, req_fout))
            b_inputs.extend(["-stream_loop", "-1", "-i", str(bp)])
            b_parts.append(
                f"[{b_idx}:a]{trim_prefix}atrim=0:{bdur:.6f},asetpts=PTS-STARTPTS,{beq}volume={bg_gain:.1f}dB,{lift_filter}"
                f"afade=t=in:st=0:d={fin:.2f}:curve=hsin,"
                f"afade=t=out:st={max(0.0, bdur - fout):.2f}:d={fout:.2f}:curve=hsin,"
                f"adelay={int(round(bst * 1000))}|{int(round(bst * 1000))},aresample=async=1:first_pts=0,apad=whole_dur={dur_arg}s[bgm{b_idx}]"
            )
        bmix = "".join(f"[bgm{i}]" for i in range(len(clamped_bgm_specs)))
        bfc = (
            ";".join(b_parts)
            + f";{bmix}amix=inputs={len(clamped_bgm_specs)}:duration=longest:dropout_transition=0:normalize=0,"
            f"atrim=0:{dur_arg},asetpts=PTS-STARTPTS[bgm_bed]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", *b_inputs,
                "-filter_complex", bfc,
                "-map", "[bgm_bed]", "-t", dur_arg,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bgm_bed_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        single_track_p = bgm_track
        if clamped_bgm_specs:
            from agvs_core.config import resolve_bgm_track_path

            single_track_p = resolve_bgm_track_path(clamped_bgm_specs[0]["file"], studio_root=studio_root)
        single_src_in = max(
            0.0,
            float(
                (bgm_tracks_spec[0].get("bgm_in_s") if bgm_tracks_spec and isinstance(bgm_tracks_spec[0], dict) and "bgm_in_s" in bgm_tracks_spec[0] else bgm_in_s)
                or 0.0
            ),
        )
        trim_prefix = f"atrim=start={single_src_in:.3f},asetpts=PTS-STARTPTS," if single_src_in > 0.001 else ""
        lift_pts = compute_bgm_dynamic_lift_curve(single_track_p, src_in_s=single_src_in, seg_dur_s=eff_total_dur, riding_gain_db=riding_gain_db)
        lift_expr = build_dynamic_lift_volume_expr(lift_pts)
        lift_filter = f"volume='exp({lift_expr})':eval=frame," if lift_expr else ""
        outro_d = min(2.2, eff_total_dur * 0.45)
        outro_st = max(0.0, eff_total_dur - outro_d)
        intro_d = min(0.6, eff_total_dur * 0.35)
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-stream_loop", "-1", "-i", str(single_track_p),
                "-af", (
                    f"{trim_prefix}atrim=0:{dur_arg},asetpts=PTS-STARTPTS,{eq_prefix}volume={riding_gain_db:.1f}dB,"
                    f"{lift_filter}afade=t=in:st=0.0:d={intro_d:.2f}:curve=hsin,"
                    f"afade=t=out:st={outro_st:.2f}:d={outro_d:.2f}:curve=hsin"
                ),
                "-t", dur_arg, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bgm_bed_stem),
            ],
            check=True,
            capture_output=True,
        )
        inst_stem_src = resolve_epidemic_instrumental_stem(single_track_p, studio_root=studio_root)
        if inst_stem_src is not None and inst_stem_src.exists():
            bgm_inst_bed_stem = resolve_project_scratch_file(proj_dir, "bgm_inst_bed_master.wav", for_write=True)
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-stream_loop", "-1", "-i", str(inst_stem_src),
                    "-af", (
                        f"{trim_prefix}atrim=0:{dur_arg},asetpts=PTS-STARTPTS,{eq_prefix}volume={riding_gain_db:.1f}dB,"
                        f"{lift_filter}afade=t=in:st=0.0:d={intro_d:.2f}:curve=hsin,"
                        f"afade=t=out:st={outro_st:.2f}:d={outro_d:.2f}:curve=hsin"
                    ),
                    "-t", dur_arg, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bgm_inst_bed_stem),
                ],
                check=True,
                capture_output=True,
            )

    for lang in languages:
        avail_vo: list[tuple[float, float, Path]] = []
        for cue in vo_cues:
            p = resolve_project_scratch_file(proj_dir, f"voiceover_{lang}_{cue['id']}_paced.wav")
            st_vo = float(cue["start_s"])
            if p.exists() and st_vo < eff_total_dur - 0.02:
                vo_dur = min(get_audio_duration(p), max(0.02, eff_total_dur - st_vo))
                avail_vo.append((st_vo, vo_dur, p))

        # Skip optional secondary languages if vo_cues were specified but not synthesized for that language
        if vo_cues and not avail_vo and lang != "en":
            continue

        sub_wins = (
            [
                (float(ls["start_s"]), min(eff_total_dur, float(ls["end_s"])))
                for ls in (live_subtitles or [])
                if "start_s" in ls and "end_s" in ls and float(ls["start_s"]) < eff_total_dur
            ]
            if not dialog_windows
            else []
        )
        vo_wins = [(st, st + dur) for st, dur, _ in avail_vo]
        speech_wins = list(dialog_windows) + sub_wins + vo_wins
        vol_expr = build_bgm_ducking_volume_expr(
            speech_wins,
            duck_db=duck_amount_db,
            ramp_s=BGM_DUCK_RAMP_S,
            merge_gap_s=BGM_SPEECH_MERGE_GAP_S,
        )
        rock_vo_eq = build_bgm_vo_midrange_duck_filter(
            speech_wins,
            bgm_track,
            bgm_tracks_spec=clamped_bgm_specs if clamped_bgm_specs else bgm_tracks_spec,
            total_dur_s=eff_total_dur,
            ramp_s=BGM_DUCK_RAMP_S,
            studio_root=studio_root,
        )
        rock_vo_eq_suffix = f",{rock_vo_eq}" if rock_vo_eq else ""

        has_inst_bed = bool(bgm_inst_bed_stem is not None and bgm_inst_bed_stem.exists() and speech_wins)
        vo_base_idx = 4 if has_inst_bed else 3
        vo_inputs: list[str] = []
        vo_parts: list[str] = []
        for vidx, (st_s, vo_dur, p) in enumerate(avail_vo):
            vo_inputs.extend(["-i", str(p)])
            vo_parts.append(
                f"[{vo_base_idx + vidx}:a]atrim=0:{vo_dur:.6f},volume=0.0dB,asetpts=PTS-STARTPTS,"
                f"adelay={int(round(st_s * 1000))}|{int(round(st_s * 1000))},aresample=async=1:first_pts=0,apad=whole_dur={dur_arg}s[vo{vidx}]"
            )

        if has_inst_bed:
            full_w, inst_w = build_vocal_stem_duck_blend_weights(
                speech_wins, ramp_s=BGM_DUCK_RAMP_S, merge_gap_s=BGM_SPEECH_MERGE_GAP_S
            )
            bgm_duck_chain = (
                f"[0:a]volume='{full_w}':eval=frame[bgm_full_w];"
                f"[3:a]volume='{inst_w}':eval=frame[bgm_inst_w];"
                f"[bgm_full_w][bgm_inst_w]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                f"volume='{vol_expr}':eval=frame{rock_vo_eq_suffix}[bgm_ducked]"
            )
        else:
            bgm_duck_chain = f"[0:a]volume='{vol_expr}':eval=frame{rock_vo_eq_suffix}[bgm_ducked]"
        if avail_vo:
            vo_mix = "".join(f"[vo{i}]" for i in range(len(avail_vo)))
            vo_fc = ";".join(vo_parts) + f";{vo_mix}amix=inputs={len(avail_vo)}:duration=longest:dropout_transition=0:normalize=0[vo_master]"
            mix_fc = (
                f"{vo_fc};{bgm_duck_chain};"
                f"[1:a][2:a][bgm_ducked][vo_master]amix=inputs=4:duration=longest:dropout_transition=0:normalize=0[out_master];"
                f"[out_master]alimiter=limit=0.78:level=false:attack=2,atrim=0:{dur_arg},asetpts=PTS-STARTPTS[norm_master]"
            )
        else:
            mix_fc = (
                f"{bgm_duck_chain};"
                f"[1:a][2:a][bgm_ducked]amix=inputs=3:duration=longest:dropout_transition=0:normalize=0[out_master];"
                f"[out_master]alimiter=limit=0.78:level=false:attack=2,atrim=0:{dur_arg},asetpts=PTS-STARTPTS[norm_master]"
            )

        out_wav = resolve_project_scratch_file(proj_dir, f"full_audio_{lang}.wav", for_write=True)
        out_m4a = resolve_project_scratch_file(proj_dir, f"full_audio_{lang}.m4a", for_write=True)
        inst_input_args = ["-i", str(bgm_inst_bed_stem)] if has_inst_bed else []
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", str(bgm_bed_stem),
                "-i", str(cam_stem),
                "-i", str(sfx_stem),
                *inst_input_args,
                *vo_inputs,
                "-filter_complex", mix_fc,
                "-map", "[norm_master]",
                "-t", dur_arg,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", str(out_wav),
                "-af", f"atrim=0:{dur_arg},asetpts=PTS-STARTPTS",
                "-t", dur_arg,
                "-ar", "48000",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(out_m4a),
            ],
            check=True,
            capture_output=True,
        )

    return riding_gain_db
