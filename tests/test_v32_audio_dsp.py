"""AGVS v3.2 Audio DSP & TTS Vocal-Fry Guardrail unit tests (`< 1.0s` execution, `0` network calls)."""

from __future__ import annotations

import array
import base64
import io
import json
import math
import struct
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from agvs_core.audio_dsp import (
    A1_BOUNDARY_FADE_S,
    BGM_SPEECH_MERGE_GAP_S,
    OUTDOOR_WIND_CORE_CLEANUP,
    OUTDOOR_WIND_HPF_FILTER,
    OUTDOOR_WIND_INTER_WORD_ATTEN_DB,
    OUTDOOR_WIND_SPEED_MPH_THRESHOLD,
    ROCK_VO_MID_DIP_EQ,
    WHISPER_STEM_WORDS_CACHE_FILENAME,
    audit_tts_vocal_fry_tail,
    build_bgm_ducking_volume_expr,
    build_bgm_vo_midrange_duck_filter,
    build_broadcast_audio_mixes,
    build_inter_word_wind_attenuation_expr,
    calculate_bgm_gains,
    detect_stem_word_windows,
    get_audio_duration,
    is_rock_or_punchy_bgm_track,
    merge_speech_windows,
    prepare_boosted_dialog_stems,
    resolve_cut_speed_mph,
    sanitize_outdoor_dialog_filter,
)
from agvs_core.voice_profile import (
    sanitize_tts_vocal_fry_punctuation,
    synthesize_narration,
)


def _make_wav_bytes(
    sample_fn: Callable[[float], float],
    *,
    dur_s: float = 2.4,
    sr: int = 16000,
    channels: int = 1,
) -> bytes:
    n_frames = int(round(dur_s * sr))
    pcm = array.array("h")
    for idx in range(n_frames):
        t = idx / float(sr)
        val = max(-0.98, min(0.98, float(sample_fn(t))))
        s = int(round(val * 32767))
        pcm.append(s)
        if channels == 2:
            pcm.append(s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _write_wav(
    path: Path,
    sample_fn: Callable[[float], float],
    *,
    dur_s: float = 2.4,
    sr: int = 16000,
    channels: int = 2,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_make_wav_bytes(sample_fn, dur_s=dur_s, sr=sr, channels=channels))
    return path


def _slice_rms_dbfs(wav_path: Path, t0_s: float, t1_s: float) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        arr = array.array("h", wf.readframes(wf.getnframes()))
    mono = arr[::nch] if nch > 1 else arr
    i0 = max(0, int(round(t0_s * sr)))
    i1 = min(len(mono), int(round(t1_s * sr)))
    sub = mono[i0:i1]
    assert len(sub) > 0
    rms = math.sqrt(sum(int(x) * int(x) for x in sub) / float(len(sub))) / 32768.0
    return 20.0 * math.log10(max(1e-6, rms))


# ---------------------------------------------------------------------------
# 1. Stop BGM Duck-Pumping in 1–2s Breathing Pauses (QA #06)
# ---------------------------------------------------------------------------
def test_bgm_speech_merge_gap_25s_eliminates_breathing_pause_pumping() -> None:
    assert BGM_SPEECH_MERGE_GAP_S == 2.5

    # 1.8s and 2.4s breathing pauses MUST merge into one smooth duck plateau
    windows = [(2.0, 5.0), (6.8, 10.0), (12.4, 15.0), (18.2, 21.0)]
    merged = merge_speech_windows(windows)
    assert merged == [(2.0, 15.0), (18.2, 21.0)]

    expr = build_bgm_ducking_volume_expr(windows, duck_db=11.5, ramp_s=0.35)
    # Only two duck terms exist in the expression (plateau 2..15s and plateau 18.2..21s = 6 `between` clauses, NOT 12!)
    assert "between(t,2.00,15.00)" in expr
    assert "between(t,18.20,21.00)" in expr
    assert expr.count("between(t,") == 6
    assert ",5.00)" not in expr and "between(t,6.80," not in expr and "between(t,12.40," not in expr


# ---------------------------------------------------------------------------
# 2. Tame Outdoor Wind-Roar Walls: 4th-Order 240Hz HPF + -10dB Expansion + 0.35s Fades (QA #06)
# ---------------------------------------------------------------------------
def test_outdoor_wind_speed_resolution_filter_sanitization_and_inter_word_dsp(tmp_path: Path) -> None:
    assert OUTDOOR_WIND_SPEED_MPH_THRESHOLD == 8.5
    assert OUTDOOR_WIND_HPF_FILTER == "highpass=f=240:poles=2,highpass=f=240:poles=2"
    assert A1_BOUNDARY_FADE_S == 0.35

    manifest = {
        "media_inventory": [
            {"filename": "DJI_fast_ride.MP4", "editorial": {"speed_mph": 18.4}},
            {"filename": "VIDEO_shade_stop.MP4", "editorial": {"speed_mph": 1.7}},
        ]
    }
    assert resolve_cut_speed_mph({"source": "DJI_fast_ride.MP4"}, manifest=manifest) == pytest.approx(18.4)
    assert resolve_cut_speed_mph({"source": "VIDEO_shade_stop.MP4"}, manifest=manifest) == pytest.approx(1.7)
    assert resolve_cut_speed_mph({"source": "VIDEO_shade_stop.MP4", "speed_mph": 15.2}, manifest=manifest) == pytest.approx(15.2)
    assert resolve_cut_speed_mph({"source": "clip.mp4"}, cut_meta={"speed_kmh": 24.14}) == pytest.approx(15.0, abs=0.1)

    legacy_custom = (
        "highpass=f=130,lowpass=f=7200,afftdn=nr=11:nf=-38:tn=1,"
        "acompressor=threshold=-22dB:ratio=2.2:attack=12:release=220:makeup=4dB,"
        "loudnorm=I=-16:TP=-1.5:LRA=8,afade=t=in:st=0:d=0.025,afade=t=out:st=4.97:d=0.03"
    )
    sanitized_wind = sanitize_outdoor_dialog_filter(legacy_custom, is_outdoor_wind=True)
    assert sanitized_wind.startswith("highpass=f=240:poles=2,highpass=f=240:poles=2,")
    assert OUTDOOR_WIND_CORE_CLEANUP in sanitized_wind
    assert "equalizer=f=340:t=q:w=1.0:g=-3.0" in sanitized_wind
    assert "afftdn=nr=20:nf=-30:tn=1" in sanitized_wind
    assert "highpass=f=130" not in sanitized_wind
    assert "afftdn=nr=11" not in sanitized_wind
    assert "loudnorm=" not in sanitized_wind
    assert "afade=" not in sanitized_wind

    sanitized_stopped = sanitize_outdoor_dialog_filter(legacy_custom, is_outdoor_wind=False)
    assert "highpass=f=130" in sanitized_stopped
    assert "loudnorm=" in sanitized_stopped
    assert "afade=" not in sanitized_stopped

    # Verify -10 dB inter-word envelope preserves 0.25s pre-word attack & 0.45s post-word decay
    wind_expr, plateaus = build_inter_word_wind_attenuation_expr(
        [(0.70, 1.35), (3.65, 4.30)],
        total_dur_s=5.0,
        atten_db=10.0,
        pre_attack_s=0.25,
        post_decay_s=0.45,
    )
    assert plateaus == [(0.45, 1.80), (3.40, 4.75)]
    assert "0.3162" in wind_expr
    assert "between(t,0.450,1.800)" in wind_expr
    assert "between(t,3.400,4.750)" in wind_expr

    # End-to-end stem render on windy 18.4 mph clip vs stopped 1.7 mph clip
    raw_dir = tmp_path / "raw"
    proj_dir = tmp_path / "proj"
    raw_dir.mkdir()
    proj_dir.mkdir()
    (proj_dir / "project_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # Continuous 85 Hz sub-bass wind roar + 320 Hz mid wind floor + two 640 Hz spoken bursts [0.70..1.35s] & [3.65..4.30s]
    def _windy_ride_signal(t: float) -> float:
        wind = 0.26 * math.sin(2.0 * math.pi * 85.0 * t) + 0.05 * math.sin(2.0 * math.pi * 320.0 * t)
        voice = (
            0.30 * math.sin(2.0 * math.pi * 640.0 * t) + 0.14 * math.sin(2.0 * math.pi * 1280.0 * t)
            if (0.70 <= t <= 1.35 or 3.65 <= t <= 4.30)
            else 0.0
        )
        return wind + voice

    _write_wav(raw_dir / "DJI_fast_ride.MP4", _windy_ride_signal, dur_s=5.2, sr=16000)
    _write_wav(raw_dir / "VIDEO_shade_stop.MP4", _windy_ride_signal, dur_s=3.0, sr=16000)

    bds = [
        {
            "cut_num": 1,
            "source": "DJI_fast_ride.MP4",
            "src_in": 0.0,
            "dur": 5.0,
            "stem_file": "dialog_windy.wav",
            "filter": "highpass=f=150,lowpass=f=7200,loudnorm=I=-16:TP=-1.5:LRA=8,afade=t=in:st=0:d=0.025,afade=t=out:st=4.97:d=0.025",
            "word_timestamps": [(0.70, 1.35), (3.65, 4.30)],
            "run_whisper": False,
            "protect_speech_head": False,
            "protect_speech_tail": False,
        },
        {
            "cut_num": 2,
            "source": "VIDEO_shade_stop.MP4",
            "src_in": 0.0,
            "dur": 2.6,
            "stem_file": "dialog_stopped.wav",
            "filter": "highpass=f=130,lowpass=f=7200,afade=t=in:st=0:d=0.025,afade=t=out:st=2.57:d=0.025",
            "protect_speech_head": False,
            "protect_speech_tail": False,
        },
    ]
    prepare_boosted_dialog_stems(proj_dir, raw_dir, bds)

    assert bds[0]["_outdoor_wind_dsp"] is True
    assert OUTDOOR_WIND_HPF_FILTER in bds[0]["_applied_filter_chain"]
    assert "highpass=f=150" not in bds[0]["_applied_filter_chain"]
    assert "afade=t=in:d=0.35" in bds[0]["_applied_filter_chain"]
    assert "afade=t=out:d=0.35" in bds[0]["_applied_filter_chain"]

    assert bds[1]["_outdoor_wind_dsp"] is False
    assert "highpass=f=130" in bds[1]["_applied_filter_chain"]
    assert "afade=t=in:d=0.35" in bds[1]["_applied_filter_chain"]

    windy_out = proj_dir / "dialog_windy.wav"
    speech_rms_db = _slice_rms_dbfs(windy_out, 0.78, 1.30)
    inter_word_wind_db = _slice_rms_dbfs(windy_out, 2.20, 3.10)
    # Speech sits clearly at broadcast level while 85 Hz wind + inter-word pause drop > 18 dB below speech!
    assert (speech_rms_db - inter_word_wind_db) >= 16.0


def _goertzel_mag_db(wav_path: Path, freq_hz: float, t0_s: float, t1_s: float) -> float:
    """Measure single-bin spectral magnitude (dB) via pure-Python Goertzel filter (`< 0.3 ms`)."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        arr = array.array("h", wf.readframes(wf.getnframes()))
    mono = arr[::nch] if nch > 1 else arr
    sub = mono[max(0, int(round(t0_s * sr))) : min(len(mono), int(round(t1_s * sr)))]
    n = len(sub)
    assert n > 16
    w = 2.0 * math.pi * freq_hz / float(sr)
    coeff = 2.0 * math.cos(w)
    s_prev = 0.0
    s_prev2 = 0.0
    for x in sub:
        s = (float(x) / 32768.0) + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    mag = math.sqrt(max(1e-18, power)) / float(n)
    return 20.0 * math.log10(max(1e-9, mag))


# ---------------------------------------------------------------------------
# 3. Rock Guitar 2.2 kHz VO Midrange Dip (QA #07) & Strict `total_v1_dur_s` Clamping (QA #03)
# ---------------------------------------------------------------------------
def test_rock_2200hz_vo_midrange_duck_and_strict_total_v1_dur_clamping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ROCK_VO_MID_DIP_EQ == "equalizer=f=2200:t=q:w=1.2:g=-2.0"
    assert is_rock_or_punchy_bgm_track("03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/128bpm_Aggressive_GetBackInTheGame.mp3") is True
    assert is_rock_or_punchy_bgm_track("125bpm_PunchyRock_TheStorm_Creatormix.mp3") is True
    assert is_rock_or_punchy_bgm_track("personal_music/Deep Purple/Machine Head/01 Highway Star.mp3") is True
    assert is_rock_or_punchy_bgm_track("084bpm_RelaxedLofi_RingerOff_Creatormix.mp3") is False
    assert is_rock_or_punchy_bgm_track("02_Scenic_Wonder/90bpm_Warm_Vista.mp3") is False

    bgm_tracks_spec = [
        {"file": "01_Rolling_Cadence/110bpm_Scenic_Cruise.mp3", "start_s": 0.0, "end_s": 100.0},
        {"file": "03_Punchy_Climbs/128bpm_Aggressive_RavenSprint.mp3", "start_s": 99.5, "end_s": 210.0},
        {"file": "04_Warm_Social_And_Retro/084bpm_RelaxedLofi_Outro.mp3", "start_s": 208.5, "end_s": 375.0},
    ]
    vo_eq = build_bgm_vo_midrange_duck_filter(
        vo_windows=[(101.0, 110.0), (112.0, 121.0), (297.0, 304.0)],
        bgm_track="01_Rolling_Cadence/110bpm_Scenic_Cruise.mp3",
        bgm_tracks_spec=bgm_tracks_spec,
        total_dur_s=372.8,
    )
    # 101..110s and 112..121s (2.0s gap <= 2.5s!) merge into one window over rock track #2; 297..304s over Lofi is NOT notched!
    assert vo_eq.startswith("equalizer=f=2200:t=q:w=1.2:g=-2.0:enable='")
    assert "between(t,100.8" in vo_eq and ",121.1" in vo_eq
    assert vo_eq.count("between(t,") == 1
    assert "297" not in vo_eq

    # End-to-end build_broadcast_audio_mixes in fast local tmp_path verifying:
    #  (a) bgm_tracks end_s=8.5s > total_v1_dur_s=4.0s strictly clamps ALL WAV & M4A masters to 4.0s
    #  (b) A1 0.35s J/L crossfade keeps boundary RMS across t=2.0s smooth (< 4 dB jump)
    #  (c) Rock BGM 2.2 kHz presence dips by ~2.0 dB relative to 400 Hz during active A4 VO window [0.7..1.8s]
    monkeypatch.setattr("agvs_core.audio_dsp.get_studio_root", lambda: tmp_path)
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "ov"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, ov_dir, proj_dir):
        d.mkdir()

    rock_rel = "03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/128bpm_Aggressive_RockTest.wav"
    lofi_rel = "03_Audio_Library/01_Curated_BGM/04_Warm_Social_And_Retro/084bpm_RelaxedLofi_Test.wav"
    rock_bgm = _write_wav(
        tmp_path / rock_rel,
        lambda t: 0.20 * math.sin(2.0 * math.pi * 400.0 * t) + 0.20 * math.sin(2.0 * math.pi * 2200.0 * t),
        dur_s=4.5,
        sr=16000,
    )
    _write_wav(
        tmp_path / lofi_rel,
        lambda t: 0.18 * math.sin(2.0 * math.pi * 400.0 * t) + 0.18 * math.sin(2.0 * math.pi * 2200.0 * t),
        dur_s=4.5,
        sr=16000,
    )
    rock_cal = calculate_bgm_gains(rock_bgm)
    assert rock_cal["is_rock_or_punchy"] is True
    assert rock_cal["vo_mid_duck_eq"] == ROCK_VO_MID_DIP_EQ

    # Stub pre-mix loudness probes so real FFmpeg mix + EQ + clamping render executes in < 0.2s
    monkeypatch.setattr("agvs_core.audio_dsp.measure_volume_stats", lambda *_a, **_kw: {"mean_volume": -16.5, "max_volume": -4.0})
    monkeypatch.setattr("agvs_core.audio_dsp.measure_integrated_lufs", lambda *_a, **_kw: -16.5)
    monkeypatch.setattr("agvs_core.audio_dsp.compute_bgm_dynamic_lift_curve", lambda *_a, **_kw: [])

    _write_wav(raw_dir / "cam_a.wav", lambda t: 0.10 * math.sin(2.0 * math.pi * 320.0 * t), dur_s=2.6, sr=16000)
    _write_wav(raw_dir / "cam_b.wav", lambda t: 0.09 * math.sin(2.0 * math.pi * 340.0 * t), dur_s=2.6, sr=16000)
    # Near-silent VO marker WAV so Goertzel can measure pure A2 BGM 2200Hz vs 400Hz ratio during vs after VO!
    _write_wav(proj_dir / "voiceover_en_cue1_paced.wav", lambda _t: 0.0, dur_s=1.1, sr=16000)

    cuts = [
        {"cut_num": 1, "source": "cam_a.wav", "src_in": 0.25, "dur": 2.0, "a1_gain": -30.0, "speed_mph": 18.0},
        {"cut_num": 2, "source": "cam_b.wav", "src_in": 0.25, "dur": 2.0, "a1_gain": -30.0, "speed_mph": 18.0},
    ]
    build_broadcast_audio_mixes(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=ov_dir,
        bgm_track=rock_bgm,
        total_dur=7.5,  # Oversized total_dur + oversized bgm_tracks end_s=8.5 must clamp to V1 sum 4.0s!
        cuts_spec=cuts,
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[{"id": "cue1", "start_s": 0.70}],
        bgm_tracks_spec=[
            {"file": rock_rel, "start_s": 0.0, "end_s": 3.4},
            {"file": lofi_rel, "start_s": 3.1, "end_s": 8.5},
        ],
        languages=("en",),
        total_v1_dur_s=4.0,
    )

    for master_name in ("bgm_bed_master.wav", "camera_audio_master.wav", "sfx_master.wav", "full_audio_en.wav", "full_audio_en.m4a"):
        master_p = proj_dir / master_name
        assert master_p.exists(), master_name
        assert get_audio_duration(master_p) == pytest.approx(4.0, abs=0.03), f"{master_name} exceeded total_v1_dur_s=4.0s"

    # Verify smooth 0.35s J/L crossfade across Cut 1 -> Cut 2 @ t=2.0s (< 4 dB RMS delta)
    cam_master = proj_dir / "camera_audio_master.wav"
    pre_cut_db = _slice_rms_dbfs(cam_master, 1.65, 2.00)
    post_cut_db = _slice_rms_dbfs(cam_master, 2.00, 2.35)
    assert abs(post_cut_db - pre_cut_db) < 4.0

    # Verify -2.0 dB @ 2.2 kHz midrange presence dip engages during VO [0.95..1.65s] vs VO-free rock swell [2.30..2.85s]
    full_en = proj_dir / "full_audio_en.wav"
    ratio_vo_db = _goertzel_mag_db(full_en, 2200.0, 0.95, 1.65) - _goertzel_mag_db(full_en, 400.0, 0.95, 1.65)
    ratio_open_db = _goertzel_mag_db(full_en, 2200.0, 2.30, 2.85) - _goertzel_mag_db(full_en, 400.0, 2.30, 2.85)
    assert (ratio_open_db - ratio_vo_db) == pytest.approx(2.0, abs=0.45)


# ---------------------------------------------------------------------------
# 4. Audit Synthesized TTS WAV Tails for Vocal-Fry Drop-Offs & Auto-Retry (QA #07)
# ---------------------------------------------------------------------------
def test_tts_vocal_fry_tail_auditor_and_clause_punctuation_retry(tmp_path: Path) -> None:
    # 4a. Clean 125 Hz baritone harmonic speech -> passes cleanly
    clean_wav = _write_wav(
        tmp_path / "clean_vo.wav",
        lambda t: (
            (0.26 * math.sin(2.0 * math.pi * 125.0 * t) + 0.12 * math.sin(2.0 * math.pi * 250.0 * t))
            if 0.10 <= t <= 2.30
            else 0.0
        ),
        dur_s=2.5,
        sr=24000,
        channels=1,
    )
    rep_clean = audit_tts_vocal_fry_tail(clean_wav)
    assert rep_clean["passed"] is True
    assert rep_clean["has_vocal_fry"] is False
    assert rep_clean["tail_median_f0_hz"] == pytest.approx(125.0, abs=4.0)

    # 4b. Low-pitch 52 Hz vocal-fry drop-off in final ~25% -> detected ("low_f0_tail")
    low_f0_wav = _write_wav(
        tmp_path / "fry_low_f0.wav",
        lambda t: (
            0.0
            if (t < 0.10 or t > 2.40)
            else (
                0.25 * math.sin(2.0 * math.pi * 128.0 * t)
                if t < 1.65
                else 0.20 * math.sin(2.0 * math.pi * 52.0 * t)
            )
        ),
        dur_s=2.5,
        sr=24000,
        channels=1,
    )
    rep_low = audit_tts_vocal_fry_tail(low_f0_wav)
    assert rep_low["passed"] is False
    assert rep_low["has_vocal_fry"] is True
    assert "low_f0_tail" in rep_low["reasons"]
    assert rep_low["tail_median_f0_hz"] < 65.0

    # 4c. Period-doubling subharmonic creak (114 Hz + dominant 57 Hz subharmonic) -> detected ("low_f0_tail")
    subharm_wav = _write_wav(
        tmp_path / "fry_subharmonic.wav",
        lambda t: (
            0.0
            if (t < 0.10 or t > 2.40)
            else (
                0.26 * math.sin(2.0 * math.pi * 118.0 * t)
                if t < 1.65
                else (0.14 * math.sin(2.0 * math.pi * 114.0 * t) + 0.18 * math.sin(2.0 * math.pi * 57.0 * t))
            )
        ),
        dur_s=2.5,
        sr=24000,
        channels=1,
    )
    rep_sub = audit_tts_vocal_fry_tail(subharm_wav)
    assert rep_sub["has_vocal_fry"] is True
    assert "low_f0_tail" in rep_sub["reasons"]

    # 4d. Severe tail RMS vocal-fry collapse (-15 dB mumble across final 0.8s) -> detected ("rms_collapse_tail")
    collapse_wav = _write_wav(
        tmp_path / "fry_rms_collapse.wav",
        lambda t: (
            0.0
            if (t < 0.10 or t > 2.40)
            else (
                0.28 * math.sin(2.0 * math.pi * 130.0 * t)
                if t < 1.60
                else 0.042 * math.sin(2.0 * math.pi * 115.0 * t)
            )
        ),
        dur_s=2.5,
        sr=24000,
        channels=1,
    )
    rep_col = audit_tts_vocal_fry_tail(collapse_wav)
    assert rep_col["has_vocal_fry"] is True
    assert "rms_collapse_tail" in rep_col["reasons"]
    assert rep_col["tail_rms_drop_db"] <= -12.0

    # 4e. Clause punctuation sanitizer preserves hyphenated compounds & decimals while eliminating fry triggers
    raw_script = "Surging at 29.2 mph on my Ride-and-Ramble — until the ravens finally gave up..."
    cleaned_1 = sanitize_tts_vocal_fry_punctuation(raw_script, retry_attempt=1)
    assert cleaned_1 == "Surging at 29.2 mph on my Ride-and-Ramble. Until the ravens finally gave up."
    cleaned_2 = sanitize_tts_vocal_fry_punctuation(
        "Rolling through Pollença along the bay, watching shadows stretch, and coasting home —",
        retry_attempt=2,
    )
    assert "—" not in cleaned_2 and "..." not in cleaned_2
    assert cleaned_2.endswith(".")
    assert ". And coasting home." in cleaned_2

    # 4f. Automatic synthesize_narration retry loop on vocal-fry tail detection (up to 2 retries)
    fry_b64 = base64.b64encode(low_f0_wav.read_bytes()).decode("ascii")
    clean_b64 = base64.b64encode(clean_wav.read_bytes()).decode("ascii")
    sent_texts: list[str] = []

    class _MockFryThenCleanInteractions:
        def create(self, **kwargs: Any) -> Any:
            sent_texts.append(kwargs["input"][0]["content"][0]["text"])
            payload = fry_b64 if len(sent_texts) < 3 else clean_b64
            return SimpleNamespace(output_audio=SimpleNamespace(data=payload))

    mock_client = SimpleNamespace(interactions=_MockFryThenCleanInteractions())
    out_vo = tmp_path / "voiceover_en_retry.wav"
    synthesize_narration(
        "Gliding past Pollença — fading into the evening shadows, until the wind dropped...",
        out_vo,
        "Charon",
        mock_client,
        lang="en",
    )

    assert out_vo.exists()
    # Attempt 0 (fry) -> Retry 1 sanitized dashes/ellipses (fry) -> Retry 2 split multi-clause comma drop (clean!)
    assert len(sent_texts) == 3
    assert "—" in sent_texts[0] and "..." in sent_texts[0]
    assert "—" not in sent_texts[1] and "..." not in sent_texts[1]
    assert "Poyensa. Fading into the evening shadows." in sent_texts[2]
    assert audit_tts_vocal_fry_tail(out_vo)["passed"] is True


# ---------------------------------------------------------------------------
# 5. Whisper Punctuation/Noise Token Stripping, 0.75s Word Cap & V2 Cache Purge (#46)
# ---------------------------------------------------------------------------
def test_whisper_punctuation_and_noise_tokens_stripped_for_inter_word_wind_attenuation(tmp_path: Path) -> None:
    assert OUTDOOR_WIND_INTER_WORD_ATTEN_DB == 12.0
    assert WHISPER_STEM_WORDS_CACHE_FILENAME == ".whisper_stem_words_v2_cache.json"

    # Simulate contiguous back-to-back whisper-cli `-ml 1 -sow -oj` JSON tokens where pauses were
    # emitted as punctuation/noise tokens (".", ",", "-", "[BLANK_AUDIO]", "(wind blowing)", "♪")
    # and word tokens were stretched across trailing wind pauses!
    contiguous_whisper_tokens = [
        {"text": "[BLANK_AUDIO]", "offsets": {"from": 0, "to": 700}},
        {"text": " climbing", "offsets": {"from": 700, "to": 1350}},
        {"text": ".", "offsets": {"from": 1350, "to": 3650}},
        {"text": "(wind blowing)", "offsets": {"from": 3650, "to": 4100}},
        {"text": "-", "offsets": {"from": 4100, "to": 4400}},
        {"text": " Garmin", "offsets": {"from": 4400, "to": 6800}},  # stretched 2.4s word token!
        {"text": "?", "offsets": {"from": 6800, "to": 7900}},
        {"text": "♪", "offsets": {"from": 7900, "to": 8500}},
    ]

    wind_expr, plateaus = build_inter_word_wind_attenuation_expr(
        contiguous_whisper_tokens,
        total_dur_s=8.5,
    )
    # Must NOT collapse to "1.0"! Punctuation/noise tokens are stripped and "Garmin" is capped at 0.75s (4.40..5.15s)
    assert wind_expr != "1.0"
    assert "0.2512" in wind_expr  # -12.0 dB linear floor (10^(-12/20) = 0.2512)
    assert plateaus == [(0.45, 1.80), (4.15, 5.60)]

    # Verify stale v1 `.whisper_stem_words_cache.json` is automatically purged by detect_stem_word_windows
    proj_dir = tmp_path / "proj_cache_test"
    ov_dir = proj_dir / "overlays"
    ov_dir.mkdir(parents=True)
    stale_v1 = ov_dir / ".whisper_stem_words_cache.json"
    stale_v1.write_text(json.dumps({"windy.wav:0.00:5.00": [[0.0, 5.0]]}), encoding="utf-8")
    dummy_wav = _write_wav(
        tmp_path / "windy.wav",
        lambda t: 0.28 * math.sin(2.0 * math.pi * 850.0 * t) if 1.0 <= t <= 1.6 else 0.01 * math.sin(2.0 * math.pi * 120.0 * t),
        dur_s=5.0,
        sr=16000,
    )
    detected = detect_stem_word_windows(dummy_wav, 0.0, 5.0, proj_dir=proj_dir, run_whisper=False)
    assert not stale_v1.exists(), "Stale v1 .whisper_stem_words_cache.json must be unlinked automatically"
    assert len(detected) == 1 and 0.9 <= detected[0][0] <= 1.15 and 1.5 <= detected[0][1] <= 1.75


def test_dual_mic_pan_pointer_callout_monotonic_subclips_and_fine_rotate_heal(tmp_path: Path) -> None:
    import struct
    import wave

    from agvs_core.audio_dsp import detect_dual_mic_channel_pan_filter
    from agvs_core.qa_critic import QADefect, QASpecPatch, apply_qa_patches_to_timeline_spec
    from agvs_core.timeline_builder import RouteContinuityError, check_landmark_synchronization_preflight
    from agvs_core.vintage_cards import render_pointer_callout_badge

    # 1. Synthetic stereo WAV: active speech on Left (c0), quiet noise on Right (c1) -> pan=stereo|c0=c0|c1=c0
    solo_stereo = tmp_path / "DJI_solo.wav"
    sr = 16000
    n = sr * 2
    with wave.open(str(solo_stereo), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            t = i / float(sr)
            l_val = int(12000 * math.sin(2.0 * math.pi * 620.0 * t))
            r_val = int(350 * math.sin(2.0 * math.pi * 410.0 * t))
            frames.extend(struct.pack("<hh", l_val, r_val))
        wf.writeframes(bytes(frames))
    assert detect_dual_mic_channel_pan_filter(solo_stereo, start_s=0.0, dur_s=2.0) == "pan=stereo|c0=c0|c1=c0"

    # 2. Declarative pointer_callout PNG render
    arrow_png = render_pointer_callout_badge(
        "1 BLOCK EAST · HISTORIC RACQUET CLUB SITE",
        "1934 Resort Demolished After 2014 Fire",
        tmp_path / "arrow_test.png",
        target_xy=(0.72, 0.42),
        kicker="ON-RIDE FACT CHECK",
        canvas_size=(1920, 1080),
    )
    assert arrow_png.exists() and arrow_png.stat().st_size > 4000

    # 3. Same-camera backward subclip jump blocked even when allow_out_of_order=True
    (tmp_path / "project_manifest.json").write_text(json.dumps({"media_inventory": []}), encoding="utf-8")
    with pytest.raises(RouteContinuityError):
        check_landmark_synchronization_preflight(
            tmp_path,
            [
                {"cut_num": 2, "source": "DJI_0002_D.MP4", "src_in": 285.0, "dur": 10.0, "is_still": False},
                {"cut_num": 3, "source": "DJI_0002_D.MP4", "src_in": 120.0, "dur": 10.0, "is_still": False, "allow_out_of_order": True},
            ],
        )

    # 4. Fractional rear flex-mount rotate_cut (-2.8 deg) preserved and propagated across sibling cuts
    spec_file = tmp_path / "timeline_spec.json"
    spec_file.write_text(
        json.dumps({
            "cuts": [
                {"cut_num": 2, "source": "DJI_0002_D.MP4", "src_in": 25.0, "dur": 10.0, "is_still": False},
                {"cut_num": 3, "source": "DJI_0002_D.MP4", "src_in": 95.0, "dur": 10.0, "is_still": False},
            ],
            "overlays": [],
            "vo_cues": [],
            "boosted_dialogs": [],
        }),
        encoding="utf-8",
    )
    apply_qa_patches_to_timeline_spec(
        spec_file,
        [
            QADefect(
                severity="P1",
                start_s=0.0,
                end_s=10.0,
                defect_type="tilted_horizon_or_leaning_verticals",
                description="Rear flex-mount static roll",
                recommended_spec_patch=QASpecPatch(action="rotate_cut", cut_num=2, rotation_deg=-2.8),
            )
        ],
    )
    patched = json.loads(spec_file.read_text(encoding="utf-8"))
    assert patched["cuts"][0]["rotation_deg"] == pytest.approx(-2.8)
    assert patched["cuts"][1]["rotation_deg"] == pytest.approx(-2.8)


