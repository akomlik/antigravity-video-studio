"""Broadcast 4-track audio DSP: 180Hz midrange BGM calibration, keyframed ducking, single-pass Studio-Dry VO, and SFX peak alignment."""

from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from agvs_core.config import find_binary, get_studio_root

DEFAULT_BGM_RIDING_DB = -17.2
MAX_BGM_RIDING_LUFS = -15.5
DEFAULT_BGM_DUCK_DB = 11.5
MAX_BGM_DUCKED_LUFS = -27.5
BGM_DUCK_RAMP_S = 0.35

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
    """Check whether a WAV stem was already processed through STUDIO_DRY_CORE_FILTER."""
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
        return "agvs_studio_dry=1" in out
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
    applied_filter = TRIM_ONLY_VO_FILTER if is_dry else STUDIO_DRY_VO_FILTER

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = out_wav.with_name(f"{out_wav.stem}.tmp_vo.wav")
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-i", str(raw_wav),
            "-filter:a", applied_filter,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            "-metadata", "comment=agvs_studio_dry=1",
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
    applied_mellow_boost = round(float(mellow_boost_db), 2) if is_mellow else 0.0
    eq_filter = "equalizer=f=1800:t=q:w=1.2:g=2.0" if is_mellow else ""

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
    }


def compute_bgm_ducked_gain_db(bgm_path: Path, target_ducked_mean_db: float | None = None) -> float:
    res = calculate_bgm_gains(bgm_path, target_ducked_db=target_ducked_mean_db)
    return float(res["ducked_gain_db"])


def merge_speech_windows(windows: list[tuple[float, float]], min_gap_s: float = 0.45) -> list[tuple[float, float]]:
    """Merge overlapping or closely spaced speech windows to prevent BGM pumping between sentences."""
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


def build_bgm_ducking_volume_expr(
    speech_windows: list[tuple[float, float]],
    duck_db: float = DEFAULT_BGM_DUCK_DB,
    ramp_s: float = BGM_DUCK_RAMP_S,
) -> str:
    """
    Build a deterministic FFmpeg keyframed `volume` expression that smoothly ducks BGM by `duck_db`
    across merged speech windows (`vo_cues` + `boosted_dialogs`) with zero compressor pumping.
    """
    merged = merge_speech_windows(speech_windows)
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

    expr = terms[0]
    for nxt in terms[1:]:
        expr = f"min({expr},{nxt})"
    return expr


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
    languages: tuple[str, ...] = ("en", "ua", "ru", "es"),
) -> dict[str, list[tuple[str, float, float, Path]]]:
    """
    Normalize and trim synthesized voiceover stems for each available language without double-dereverb or atempo stretching,
    and enforce non-overlap between adjacent cues.
    """
    resolved_by_lang: dict[str, list[tuple[str, float, float, Path]]] = {}
    if not vo_cues:
        return resolved_by_lang

    for lang in languages:
        lang_items: list[tuple[str, float, float, Path]] = []
        for cue in vo_cues:
            cue_key = cue["id"]
            start_s = float(cue["start_s"])
            max_dur = float(cue.get("max_dur_s", 25.0))
            raw_wav = proj_dir / f"voiceover_{lang}_{cue_key}.wav"
            paced_wav = proj_dir / f"voiceover_{lang}_{cue_key}_paced.wav"
            if raw_wav.exists():
                pace_and_normalize_vo_cue(raw_wav, paced_wav, max_dur_s=max_dur)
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


def prepare_boosted_dialog_stems(proj_dir: Path, raw_dir: Path, boosted_dialogs: list[dict[str, Any]]) -> None:
    """Extract sample-accurate boosted live dialogue stems normalized to -16 LUFS with head & tail cutoff protection."""
    if not boosted_dialogs:
        return
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    default_af = (
        "highpass=f=170,highpass=f=170,lowpass=f=5800,"
        "afftdn=nr=15:nf=-38:tn=1,"
        "acompressor=threshold=-24dB:ratio=2.5:attack=12:release=220:makeup=6dB,"
        "loudnorm=I=-16:TP=-1.5:LRA=9"
    )
    for bd in boosted_dialogs:
        if bd.get("stem_only", False) or not bd.get("source"):
            continue
        src = raw_dir / bd["source"]
        dst = proj_dir / bd["stem_file"]
        src_in = float(bd.get("src_in", 0.0))
        requested_dur = float(bd.get("stem_dur", bd["dur"]))
        if bd.get("protect_speech_head", True):
            _audit_speech_head_and_modulation(
                src,
                src_in,
                requested_dur,
                cut_num=bd.get("cut_num", "?"),
                stem_file=str(bd.get("stem_file", "")),
            )
        dur = (
            _auto_extend_clipped_speech_tail(src, src_in, requested_dur)
            if "stem_dur" not in bd and bd.get("protect_speech_tail", True)
            else requested_dur
        )
        bd["_effective_stem_dur"] = dur
        raw_af = str(bd.get("filter") or default_af)
        # Strip any hardcoded early `afade=t=out:...` inside custom filters so `_effective_stem_dur` is never muted early!
        clean_af = re.sub(r",?\bafade=t=out:[^,]+", "", raw_af).strip(",")
        fout_st = max(0.0, dur - 0.025)
        chain = (
            f"atrim=start={src_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.015,{clean_af},afade=t=out:st={fout_st:.3f}:d=0.025"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", str(src),
                "-filter:a", chain,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(dst),
            ],
            check=True,
            capture_output=True,
        )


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
    languages: tuple[str, ...] = ("en", "ua", "ru", "es"),
    bgm_in_s: float = 0.0,
    bgm_duck_db: float | None = None,
) -> float:
    """
    Build sample-accurate 4-track broadcast audio masters (`full_audio_{lang}.m4a`) with:
    - A1 camera audio + boosted live dialogue stems
    - A2 BGM calibrated via 180 Hz midrange RMS + keyframed 11.5 dB speech ducking (supports multi-phase bgm_tracks)
    - A3 peak-aligned SFX cues
    - A4 single-pass Studio-Dry narration cues (gracefully handling 0-VO or 0-video slideshows)
    """
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    studio_root = get_studio_root()
    bd_by_cut = {int(bd["cut_num"]): bd for bd in boosted_dialogs}

    cam_inputs: list[str] = []
    cam_filter_parts: list[str] = []
    cam_labels: list[str] = []
    dialog_windows: list[tuple[float, float]] = []
    curr_t = 0.0
    input_idx = 0

    for cut in cuts_spec:
        cut_num = int(cut["cut_num"])
        dur = float(cut["dur"])
        if cut_num in bd_by_cut:
            bd = bd_by_cut[cut_num]
            stem_p = proj_dir / bd["stem_file"]
            gain_db = float(bd.get("mix_gain_db", 0.0))
            stem_in = float(bd.get("stem_in", 0.0))
            stem_avail = (
                max(0.05, get_audio_duration(stem_p) - stem_in)
                if stem_p.exists()
                else float(bd.get("_effective_stem_dur", bd.get("stem_dur", dur)))
            )
            eff_dlg_dur = min(max(dur, stem_avail), max(0.05, total_dur - curr_t))
            fout_st = max(0.0, eff_dlg_dur - 0.025)
            cam_inputs.extend(["-i", str(stem_p)])
            cam_filter_parts.append(
                f"[{input_idx}:a]volume={gain_db:.1f}dB,atrim=start={stem_in:.3f}:duration={eff_dlg_dur:.3f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:st=0:d=0.012,afade=t=out:st={fout_st:.3f}:d=0.025,"
                f"adelay={int(round(curr_t * 1000))}|{int(round(curr_t * 1000))},apad=whole_dur={total_dur}s[c{cut_num}]"
            )
            cam_labels.append(f"[c{cut_num}]")
            if bd.get("duck_bgm", True):
                if "duck_start_offset_s" in bd:
                    duck_off = max(0.0, float(bd.get("duck_start_offset_s", 0.0)))
                    if curr_t + duck_off < curr_t + eff_dlg_dur:
                        dialog_windows.append((curr_t + duck_off, curr_t + eff_dlg_dur))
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
            curr_t += dur
            continue
        else:
            src = cut["source"]
            src_in = float(cut.get("src_in", 0.0))
            p = overlays_dir / src if (overlays_dir / src).exists() else raw_dir / src
            fast_seek = max(0.0, src_in - 1.5)
            rel_in = src_in - fast_seek
            fout_st = max(0.0, dur - 0.020)
            if fast_seek > 0.01:
                cam_inputs.extend(["-ss", f"{fast_seek:.3f}", "-t", f"{rel_in + dur + 0.5:.3f}", "-i", str(p)])
            else:
                cam_inputs.extend(["-t", f"{rel_in + dur + 0.5:.3f}", "-i", str(p)])
            gain_val = float(cut.get("a1_gain") if cut.get("a1_gain") is not None else -14.0)
            cam_filter_parts.append(
                f"[{input_idx}:a]atrim=start={rel_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
                f"highpass=f=90,volume={gain_val:.1f}dB,"
                f"afade=t=in:st=0:d=0.012,afade=t=out:st={fout_st:.3f}:d=0.020,"
                f"adelay={int(round(curr_t * 1000))}|{int(round(curr_t * 1000))},apad=whole_dur={total_dur}s[c{cut_num}]"
            )
            cam_labels.append(f"[c{cut_num}]")
            input_idx += 1
        curr_t += dur

    cam_stem = proj_dir / "camera_audio_master.wav"
    if input_idx > 0:
        cam_mix_inputs = "".join(cam_labels)
        cam_fc = ";".join(cam_filter_parts) + f";{cam_mix_inputs}amix=inputs={input_idx}:duration=first:dropout_transition=0:normalize=0[cam_master]"
        subprocess.run(
            [
                ffmpeg_bin, "-y", *cam_inputs,
                "-filter_complex", cam_fc,
                "-map", "[cam_master]", "-t", str(total_dur),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(cam_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        subprocess.run(
            [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(total_dur), "-c:a", "pcm_s16le", str(cam_stem)],
            check=True,
            capture_output=True,
        )

    sfx_stem = proj_dir / "sfx_master.wav"
    if sfx_cues:
        sfx_inputs: list[str] = []
        sfx_parts: list[str] = []
        for idx, sc in enumerate(sfx_cues):
            p = studio_root / "03_Audio_Library" / "02_SFX" / sc["file"]
            sfx_inputs.extend(["-i", str(p)])
            sgain = float(sc.get("gain_db", -10.0))
            st_s = resolve_sfx_start_s(sc["file"], float(sc["start_s"]), align_peak=bool(sc.get("align_peak", False)))
            sfx_parts.append(
                f"[{idx}:a]volume={sgain:.1f}dB,asetpts=PTS-STARTPTS,"
                f"adelay={int(st_s * 1000)}|{int(st_s * 1000)},apad=whole_dur={total_dur}s[sfx{idx}]"
            )
        sfx_mix = "".join(f"[sfx{i}]" for i in range(len(sfx_cues)))
        sfx_fc = ";".join(sfx_parts) + f";{sfx_mix}amix=inputs={len(sfx_cues)}:duration=first:dropout_transition=0:normalize=0[sfx_master]"
        subprocess.run(
            [
                ffmpeg_bin, "-y", *sfx_inputs,
                "-filter_complex", sfx_fc,
                "-map", "[sfx_master]", "-t", str(total_dur),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(sfx_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        subprocess.run(
            [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(total_dur), "-c:a", "pcm_s16le", str(sfx_stem)],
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
        dur_s=total_dur,
    )
    riding_gain_db = float(bgm_calib["riding_gain_db"])
    duck_amount_db = float(bgm_duck_db) if bgm_duck_db is not None else float(bgm_calib["swell_boost_db"])
    eq_filter = str(bgm_calib["eq_filter"])
    eq_prefix = f"{eq_filter}," if eq_filter else ""

    # Pre-render continuous (or multi-phase crossfaded) un-ducked BGM bed at riding_gain_db
    bgm_bed_stem = proj_dir / "bgm_bed_master.wav"
    if bgm_tracks_spec and len(bgm_tracks_spec) > 1:
        b_inputs: list[str] = []
        b_parts: list[str] = []
        for b_idx, b_item in enumerate(bgm_tracks_spec):
            from agvs_core.config import resolve_bgm_track_path

            bp = resolve_bgm_track_path(b_item["file"], studio_root=studio_root)
            bst = float(b_item.get("start_s", 0.0))
            bed_end = float(b_item.get("end_s", total_dur))
            bdur = max(0.5, bed_end - bst)
            b_src_in = max(0.0, float(b_item.get("bgm_in_s", 0.0) or 0.0))
            bc = calculate_bgm_gains(bp, duck_amount_db=eff_duck_arg, start_s=b_src_in, dur_s=bdur)
            bg_gain = float(bc["riding_gain_db"])
            beq = f"{bc['eq_filter']}," if bc["eq_filter"] else ""
            trim_prefix = f"atrim=start={b_src_in:.3f},asetpts=PTS-STARTPTS," if b_src_in > 0.001 else ""
            lift_pts = compute_bgm_dynamic_lift_curve(bp, src_in_s=b_src_in, seg_dur_s=bdur, riding_gain_db=bg_gain)
            lift_expr = build_dynamic_lift_volume_expr(lift_pts)
            lift_filter = f"volume='exp({lift_expr})':eval=frame," if lift_expr else ""
            fin = 0.6 if b_idx == 0 else 1.8
            fout = 2.2 if b_idx == len(bgm_tracks_spec) - 1 else 1.8
            b_inputs.extend(["-stream_loop", "-1", "-i", str(bp)])
            b_parts.append(
                f"[{b_idx}:a]{trim_prefix}atrim=0:{bdur:.3f},asetpts=PTS-STARTPTS,{beq}volume={bg_gain:.1f}dB,{lift_filter}"
                f"afade=t=in:st=0:d={fin:.2f}:curve=hsin,"
                f"afade=t=out:st={max(0.0, bdur - fout):.2f}:d={fout:.2f}:curve=hsin,"
                f"adelay={int(bst * 1000)}|{int(bst * 1000)},apad=whole_dur={total_dur}s[bgm{b_idx}]"
            )
        bmix = "".join(f"[bgm{i}]" for i in range(len(bgm_tracks_spec)))
        bfc = ";".join(b_parts) + f";{bmix}amix=inputs={len(bgm_tracks_spec)}:duration=first:dropout_transition=0:normalize=0[bgm_bed]"
        subprocess.run(
            [
                ffmpeg_bin, "-y", *b_inputs,
                "-filter_complex", bfc,
                "-map", "[bgm_bed]", "-t", str(total_dur),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bgm_bed_stem),
            ],
            check=True,
            capture_output=True,
        )
    else:
        single_src_in = max(
            0.0,
            float(
                (bgm_tracks_spec[0].get("bgm_in_s") if bgm_tracks_spec and isinstance(bgm_tracks_spec[0], dict) and "bgm_in_s" in bgm_tracks_spec[0] else bgm_in_s)
                or 0.0
            ),
        )
        trim_prefix = f"atrim=start={single_src_in:.3f},asetpts=PTS-STARTPTS," if single_src_in > 0.001 else ""
        lift_pts = compute_bgm_dynamic_lift_curve(bgm_track, src_in_s=single_src_in, seg_dur_s=total_dur, riding_gain_db=riding_gain_db)
        lift_expr = build_dynamic_lift_volume_expr(lift_pts)
        lift_filter = f"volume='exp({lift_expr})':eval=frame," if lift_expr else ""
        outro_st = max(0.0, total_dur - 2.2)
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-stream_loop", "-1", "-i", str(bgm_track),
                "-af", f"{trim_prefix}{eq_prefix}volume={riding_gain_db:.1f}dB,{lift_filter}afade=t=in:st=0.0:d=0.6:curve=hsin,afade=t=out:st={outro_st:.2f}:d=2.2:curve=hsin",
                "-t", str(total_dur), "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bgm_bed_stem),
            ],
            check=True,
            capture_output=True,
        )

    for lang in languages:
        avail_vo: list[tuple[float, float, Path]] = []
        for cue in vo_cues:
            p = proj_dir / f"voiceover_{lang}_{cue['id']}_paced.wav"
            if p.exists():
                avail_vo.append((float(cue["start_s"]), get_audio_duration(p), p))

        # Skip optional secondary languages if vo_cues were specified but not synthesized for that language
        if vo_cues and not avail_vo and lang != "en":
            continue

        sub_wins = (
            [
                (float(ls["start_s"]), float(ls["end_s"]))
                for ls in (live_subtitles or [])
                if "start_s" in ls and "end_s" in ls
            ]
            if not dialog_windows
            else []
        )
        speech_wins = list(dialog_windows) + sub_wins + [(st, st + dur) for st, dur, _ in avail_vo]
        vol_expr = build_bgm_ducking_volume_expr(speech_wins, duck_db=duck_amount_db, ramp_s=BGM_DUCK_RAMP_S)

        vo_inputs: list[str] = []
        vo_parts: list[str] = []
        for vidx, (st_s, _, p) in enumerate(avail_vo):
            vo_inputs.extend(["-i", str(p)])
            vo_parts.append(
                f"[{3 + vidx}:a]volume=0.0dB,asetpts=PTS-STARTPTS,"
                f"adelay={int(st_s * 1000)}|{int(st_s * 1000)},apad=whole_dur={total_dur}s[vo{vidx}]"
            )

        bgm_duck_chain = f"[0:a]volume='{vol_expr}':eval=frame[bgm_ducked]"
        if avail_vo:
            vo_mix = "".join(f"[vo{i}]" for i in range(len(avail_vo)))
            vo_fc = ";".join(vo_parts) + f";{vo_mix}amix=inputs={len(avail_vo)}:duration=first:dropout_transition=0:normalize=0[vo_master]"
            mix_fc = (
                f"{vo_fc};{bgm_duck_chain};"
                f"[1:a][2:a][bgm_ducked][vo_master]amix=inputs=4:duration=first:dropout_transition=0:normalize=0[out_master];"
                f"[out_master]alimiter=limit=0.78:level=false:attack=2[norm_master]"
            )
        else:
            mix_fc = (
                f"{bgm_duck_chain};"
                f"[1:a][2:a][bgm_ducked]amix=inputs=3:duration=first:dropout_transition=0:normalize=0[out_master];"
                f"[out_master]alimiter=limit=0.78:level=false:attack=2[norm_master]"
            )

        out_wav = proj_dir / f"full_audio_{lang}.wav"
        out_m4a = proj_dir / f"full_audio_{lang}.m4a"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", str(bgm_bed_stem),
                "-i", str(cam_stem),
                "-i", str(sfx_stem),
                *vo_inputs,
                "-filter_complex", mix_fc,
                "-map", "[norm_master]",
                "-t", str(total_dur),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [ffmpeg_bin, "-y", "-i", str(out_wav), "-c:a", "aac", "-b:a", "192k", str(out_m4a)],
            check=True,
            capture_output=True,
        )

    return riding_gain_db
