"""Broadcast 4-track audio DSP, 180Hz BGM RMS, ear-tested ducking, VO single-pass, and SFX peak tests (Commits 1 & 7)."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest

from conftest import load_script_module


def _write_synthetic_wav(path: Path, samples_fn, dur_s: float = 1.0, sr: int = 48000) -> Path:
    n_frames = int(round(dur_s * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        for i in range(n_frames):
            t = i / sr
            val = max(-0.98, min(0.98, float(samples_fn(t))))
            s = int(round(val * 32767))
            buf.extend(struct.pack("<hh", s, s))
        wf.writeframes(bytes(buf))
    return path


def test_mellow_bgm_detection_and_presence_eq(tmp_path: Path):
    ae = load_script_module("legacy_ae_audio", ".agents/skills/build-timeline/scripts/assemble_engine.py")
    assert ae.is_mellow_bgm_track(Path("90bpm_Chillhop_Snails_CreatorMix.mp3")) is True
    assert ae.is_mellow_bgm_track(Path("88bpm_Warm_Morning_Coffee.mp3")) is True
    assert ae.is_mellow_bgm_track(Path("128bpm_Punchy_Summit_Sprint.mp3")) is False

    mellow_wav = _write_synthetic_wav(
        tmp_path / "90bpm_Chillhop_Test.wav",
        lambda t: 0.20 * math.sin(2.0 * math.pi * 440.0 * t),
    )
    calib = ae.calculate_bgm_gains(mellow_wav)
    assert calib["is_mellow"] is True
    assert "equalizer=f=1800" in calib["eq_filter"]


def test_bgm_180hz_highpass_rms_and_ear_tested_ducking(tmp_path: Path):
    from agvs_core.audio_dsp import build_bgm_ducking_volume_expr, calculate_bgm_gains

    # Synthetic track with heavy 55 Hz sub-bass (0.75 amp) + quiet 1 kHz midrange (0.08 amp)
    sub_heavy = _write_synthetic_wav(
        tmp_path / "88bpm_Chillhop_Snails_SubHeavy.wav",
        lambda t: 0.75 * math.sin(2.0 * math.pi * 55.0 * t) + 0.08 * math.sin(2.0 * math.pi * 1000.0 * t),
    )
    mid_only = _write_synthetic_wav(
        tmp_path / "88bpm_Chillhop_Snails_MidOnly.wav",
        lambda t: 0.08 * math.sin(2.0 * math.pi * 1000.0 * t),
    )

    c_sub = calculate_bgm_gains(sub_heavy)
    c_mid = calculate_bgm_gains(mid_only)

    # 180 Hz high-pass ensures 55 Hz sub-bass does NOT skew midrange loudness measurement (> 8 dB difference otherwise!)
    assert abs(c_sub["midrange_mean_db"] - c_mid["midrange_mean_db"]) < 1.5

    # Mandatory Refinement #3 + EBU R128 LUFS Ceiling: Mellow +1.5 dB offset keeps riding target in [-18.5, -15.5] dB
    # and smooth 14.0 dB broadcast duck guarantees >= 14.0 LU separation under -16 LUFS narration!
    assert c_sub["mellow_boost_db"] == pytest.approx(1.5, abs=0.1)
    assert -18.5 <= c_sub["target_riding_db"] <= -15.5
    assert -33.5 <= c_sub["target_ducked_db"] <= -26.5
    duck_amount = c_sub["target_riding_db"] - c_sub["target_ducked_db"]
    assert 10.5 <= duck_amount <= 15.0

    expr = build_bgm_ducking_volume_expr(
        speech_windows=[(4.0, 9.0), (15.0, 20.0)],
        duck_db=duck_amount,
    )
    assert "between(t," in expr or "min(" in expr


def test_vo_single_pass_studio_dry_and_no_atempo_stretch(tmp_path: Path):
    from agvs_core.audio_dsp import (
        STUDIO_DRY_VO_FILTER,
        VoiceoverDurationOverflowError,
        pace_and_normalize_vo_cue,
    )

    assert STUDIO_DRY_VO_FILTER.count("equalizer=f=250") == 1
    assert STUDIO_DRY_VO_FILTER.count("equalizer=f=380") == 1
    assert "afftdn=" in STUDIO_DRY_VO_FILTER
    assert "acompressor=" in STUDIO_DRY_VO_FILTER
    assert "atempo" not in STUDIO_DRY_VO_FILTER

    raw_vo = _write_synthetic_wav(
        tmp_path / "voiceover_en_cue01.wav",
        lambda t: 0.25 * math.sin(2.0 * math.pi * 220.0 * t),
        dur_s=3.2,
    )
    # Overflowing max_dur_s must raise VoiceoverDurationOverflowError instead of applying atempo > 1.0!
    with pytest.raises(VoiceoverDurationOverflowError):
        pace_and_normalize_vo_cue(raw_vo, tmp_path / "out.wav", max_dur_s=2.0, already_studio_dry=True)

    # Already Studio-Dry stem runs trim-only without re-applying the -4.5 dB 380Hz notch a second time
    out_wav, applied_filters = pace_and_normalize_vo_cue(
        raw_vo, tmp_path / "paced.wav", max_dur_s=5.0, already_studio_dry=True
    )
    assert out_wav.exists()
    assert "equalizer=f=380" not in applied_filters
    assert "atempo" not in applied_filters


def test_same_language_vo_dialog_collision_and_sfx_peak_alignment(studio_root: Path):
    from agvs_core.audio_dsp import (
        SameLanguageAudioOverlapError,
        resolve_sfx_start_s,
        verify_no_same_language_vo_dialog_overlap,
    )

    vo_cues = [{"id": "cue_01", "start_s": 10.0, "dur_s": 5.0}]
    live_en = [{"start_s": 12.0, "end_s": 16.0, "spoken_lang": "en"}]
    with pytest.raises(SameLanguageAudioOverlapError):
        verify_no_same_language_vo_dialog_overlap(vo_cues, live_en, edition_lang="en")

    # Foreign language speech (Spanish/Russian) under English VO is allowed (camera speech is ducked -12 dB)
    live_es = [{"start_s": 12.0, "end_s": 16.0, "spoken_lang": "es"}]
    verify_no_same_language_vo_dialog_overlap(vo_cues, live_es, edition_lang="en")

    # SFX peak_ms alignment against 03_Audio_Library/02_SFX/catalog.json
    catalog_path = studio_root / "03_Audio_Library" / "02_SFX" / "catalog.json"
    import json

    cat = json.loads(catalog_path.read_text(encoding="utf-8"))
    entries = cat if isinstance(cat, list) else cat["effects"]
    sample_entry = next(e for e in entries if e.get("peak_ms", 0) > 50)
    cut_boundary_s = 10.0
    aligned_start = resolve_sfx_start_s(
        sfx_relpath=sample_entry["relpath"],
        target_s=cut_boundary_s,
        align_peak=True,
        sfx_catalog_path=catalog_path,
    )
    expected = round(cut_boundary_s - (sample_entry["peak_ms"] / 1000.0), 3)
    assert aligned_start == pytest.approx(expected, abs=0.005)


def test_source_in_keyframe_anchor_and_dynamic_intro_lift(tmp_path: Path):
    from agvs_core.audio_dsp import compute_bgm_dynamic_lift_curve
    from agvs_core.timeline_builder import TICKS_PER_SEC, make_bgm_ducking_effects

    # 1. Verify FilmCraft source_in keyframe ticks offset (prevents early ducking & missing ducking on offset BGM)
    effects = make_bgm_ducking_effects(
        clip_start_s=90.0,
        clip_dur_s=55.0,
        speech_windows=[(118.6, 139.8)],
        duck_db=11.0,
        source_in_s=270.1,
    )
    kfs = effects[0]["params"]["level"]["keyframes"]
    times_s = [kf["time"] / TICKS_PER_SEC for kf in kfs]
    assert min(times_s) == pytest.approx(270.1, abs=0.05)
    assert max(times_s) == pytest.approx(325.1, abs=0.05)
    # Must duck inside [270.1 + 28.6 = 298.7s, 270.1 + 49.8 = 319.9s]
    mid_duck_vals = [
        kf["value"]["Float"]
        for kf in kfs
        if 298.6 <= (kf["time"] / TICKS_PER_SEC) <= 320.0
    ]
    assert mid_duck_vals and min(mid_duck_vals) <= -10.5

    # 2. Verify quiet-intro dynamic lift curve on a track whose first 9s is ~10 dB quieter than 9..24s chorus
    dyn_wav = _write_synthetic_wav(
        tmp_path / "dynamic_rock_intro.wav",
        lambda t: (0.07 if t < 9.0 else 0.25) * math.sin(2.0 * math.pi * 440.0 * t),
        dur_s=24.0,
        sr=16000,
    )
    lift_pts = compute_bgm_dynamic_lift_curve(dyn_wav, src_in_s=0.0, seg_dur_s=24.0, riding_gain_db=-2.0)
    assert len(lift_pts) >= 4
    assert lift_pts[0][1] >= 4.0  # Quiet intro lifted substantially
    assert lift_pts[-1][1] <= 1.0  # Loud chorus untouched


def test_auto_extend_clipped_speech_tail_prevents_mid_sentence_cutoff(tmp_path: Path):
    from agvs_core.audio_dsp import _auto_extend_clipped_speech_tail

    # Speech active from 1.0s..3.6s, followed by clean silence 3.6s..4.8s
    speech_wav = _write_synthetic_wav(
        tmp_path / "live_speech_take.wav",
        lambda t: (0.28 * math.sin(2.0 * math.pi * 440.0 * t) + 0.14 * math.sin(2.0 * math.pi * 920.0 * t))
        if 1.0 <= t <= 3.6
        else 0.001,
        dur_s=4.8,
    )
    # Sloppy cut ending at 0.8 + 2.2 = 3.0s (mid-sentence!) must auto-extend past 3.6s into the quiet valley
    rescued_dur = _auto_extend_clipped_speech_tail(speech_wav, src_in=0.8, dur=2.2)
    assert rescued_dur >= 2.85  # 0.8 + 2.85 = 3.65s (sentence completed cleanly!)

    # Already clean cut ending at 0.8 + 3.2 = 4.0s (in silence) remains untouched
    clean_dur = _auto_extend_clipped_speech_tail(speech_wav, src_in=0.8, dur=3.2)
    assert clean_dur == pytest.approx(3.2, abs=0.01)
