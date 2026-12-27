from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest

from agvs_core.audio_dsp import (
    TRIM_ONLY_VO_FILTER,
    VoiceoverDurationOverflowError,
    has_studio_dry_marker,
    is_human_vo_stem,
    pace_and_normalize_vo_cue,
    prepare_paced_voiceovers,
)
from agvs_core.qa_critic import QADefect, QAReport, QASpecPatch, apply_qa_patches_to_timeline_spec
from agvs_core.storage_hygiene import evacuate_catalog_transient_files, stage_c_sunset_cold_raw_video


def _write_mono_wav(path: Path, dur_s: float = 3.2, sr: int = 48000, freq_hz: float = 11000.0) -> None:
    """Write a 48 kHz mono WAV (defaulting to 11 kHz high-band tone above the 9.2 kHz TTS lowpass cutoff)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(dur_s * sr)
    samples = [int(11000 * math.sin(2.0 * math.pi * freq_hz * (i / sr))) for i in range(n)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{n}h", *samples))


def test_human_vo_bypasses_9200hz_tts_lowpass_and_gets_gap_headroom(tmp_path: Path) -> None:
    raw_wav = tmp_path / "voiceover_en_cue01.wav"
    _write_mono_wav(raw_wav, dur_s=3.4, sr=48000, freq_hz=11500.0)
    raw_wav.with_suffix(".wav.studio_dry").write_text("agvs_human_vo=1\n", encoding="utf-8")

    assert has_studio_dry_marker(raw_wav) is True
    assert is_human_vo_stem(raw_wav) is True

    paced_wav = tmp_path / "voiceover_en_cue01_paced.wav"
    _, applied_filter = pace_and_normalize_vo_cue(raw_wav, paced_wav, max_dur_s=5.0)
    assert applied_filter.startswith(TRIM_ONLY_VO_FILTER)
    assert "lowpass" not in applied_filter
    assert "afftdn" not in applied_filter
    assert "loudnorm" not in applied_filter

    # Verify 11.5 kHz vocal air was NOT stripped by a 9.2 kHz TTS lowpass filter
    with wave.open(str(paced_wav), "rb") as wf:
        raw_bytes = wf.readframes(wf.getnframes())
    n_samples = len(raw_bytes) // 2
    vals = struct.unpack(f"<{n_samples}h", raw_bytes)
    peak_amp = max(abs(v) for v in vals) if vals else 0
    assert peak_amp > 4500, f"Expected 11.5 kHz human vocal air to survive intact, got peak={peak_amp}"

    # Verify prepare_paced_voiceovers allows natural human cadence (+1.4s over conservative max_dur_s=2.0)
    # when the next VO cue starts at 8.0s (plenty of open gap)
    paced_wav.unlink(missing_ok=True)
    vo_cues = [
        {"id": "cue01", "start_s": 1.0, "max_dur_s": 2.0},
        {"id": "cue02", "start_s": 8.0, "max_dur_s": 3.0},
    ]
    resolved = prepare_paced_voiceovers(tmp_path, vo_cues, languages=("en",))
    assert len(resolved["en"]) == 1
    assert resolved["en"][0][2] > 3.0

    # Verify genuine cue-to-cue collision still raises VoiceoverDurationOverflowError
    paced_wav.unlink(missing_ok=True)
    colliding_cues = [
        {"id": "cue01", "start_s": 1.0, "max_dur_s": 2.0},
        {"id": "cue02", "start_s": 3.5, "max_dur_s": 3.0},
    ]
    with pytest.raises(VoiceoverDurationOverflowError):
        prepare_paced_voiceovers(tmp_path, colliding_cues, languages=("en",))


def test_evacuate_relocates_human_vo_to_raw_vault_and_stage_c_protects_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio_root = tmp_path / "studio"
    hot_root = tmp_path / "hot_movies"
    cold_root = tmp_path / "cold_movies"
    scratch_root = tmp_path / "build_scratch"

    monkeypatch.setenv("HOT_MEDIA_DIR", str(hot_root))
    monkeypatch.setenv("COLD_MEDIA_DIR", str(cold_root))
    monkeypatch.setenv("AGVS_BUILD_SCRATCH_DIR", str(scratch_root))

    cat_dir = studio_root / "04_Project_Catalog" / "2025" / "2025-06-01_Test_Human_VO"
    raw_dir = hot_root / "2025" / "2025-06-01_Test_Human_VO"
    cat_dir.mkdir(parents=True)
    raw_dir.mkdir(parents=True)
    (studio_root / "studio.conf").write_text("{}", encoding="utf-8")

    (cat_dir / "Storyboard.md").write_text("# Storyboard\n", encoding="utf-8")
    (cat_dir / "narration_scripts.json").write_text(json.dumps({"ru": {"cue01": "Привет"}}), encoding="utf-8")
    (cat_dir / "guides").mkdir()
    (cat_dir / "guides" / "guide_ru_Charon.m4a").write_bytes(b"G" * 8192)
    (cat_dir / "human_vo").mkdir()
    _write_mono_wav(cat_dir / "human_vo" / "voiceover_ru_cue01.wav", dur_s=2.0)

    res = evacuate_catalog_transient_files(
        cat_dir,
        studio_root=studio_root,
        scratch_root=scratch_root,
        include_recent=True,
    )
    assert res["status"] == "evacuated"
    assert "guides" in res["items"]
    assert "human_vo" in res["items"]
    assert (cat_dir / "human_vo").is_symlink()
    assert (raw_dir / "human_vo" / "voiceover_ru_cue01.wav").exists()
    assert (scratch_root / "2025" / "2025-06-01_Test_Human_VO" / "guides" / "guide_ru_Charon.m4a").exists()

    # Verify Stage C (>365d raw video sunset) deletes raw .MP4 camera rolls while protecting human_vo/*.wav!
    cold_proj = cold_root / "2025" / "2025-06-01_Test_Human_VO"
    cold_proj.mkdir(parents=True)
    (cold_proj / "DJI_0001_D.MP4").write_bytes(b"V" * 16384)
    (cold_proj / "human_vo").mkdir()
    _write_mono_wav(cold_proj / "human_vo" / "voiceover_ru_cue01.wav", dur_s=2.0)
    (cat_dir / "youtube_metadata.json").write_text(
        json.dumps({"published_video_id": "abc12345678", "flickr_publishing": "skip"}),
        encoding="utf-8",
    )

    sunset_res = stage_c_sunset_cold_raw_video(
        cat_dir,
        studio_root=studio_root,
        cold_root=cold_root,
        sunset_after_days=30,
        enforce_space_pressure=False,
        allow_latest_event=True,
        confirm_sunset=True,
    )
    assert sunset_res["status"] == "sunset_purged"
    assert not (cold_proj / "DJI_0001_D.MP4").exists()
    assert (cold_proj / "human_vo" / "voiceover_ru_cue01.wav").exists()


def test_qa_critic_rewrite_vo_cue_protects_recorded_human_vo(tmp_path: Path) -> None:
    proj = tmp_path / "2026-12-22_Test_QA_Human_VO"
    proj.mkdir(parents=True)
    spec = {
        "edition": "en",
        "cuts": [{"cut_num": 1, "source": "DJI_0001.MP4", "src_in": 0.0, "dur": 10.0}],
        "vo_cues": [{"id": "cue01", "start_s": 1.0, "max_dur_s": 6.0, "text": "Wide-open asphalt.", "text_ru": "Широкий асфальт."}],
    }
    (proj / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (proj / "narration_scripts.json").write_text(
        json.dumps({"en": {"cue01": "Wide-open asphalt."}, "ru": {"cue01": "Широкий асфальт."}}, ensure_ascii=False),
        encoding="utf-8",
    )
    # Record a real human take for RU only; EN remains synthetic TTS
    _write_mono_wav(proj / "human_vo" / "voiceover_ru_cue01.wav", dur_s=2.5)

    report = QAReport(
        overall_pass=False,
        summary="Surface material contradiction",
        defects=[
            QADefect(
                severity="P1",
                defect_type="visual_factual_contradiction",
                start_s=1.0,
                end_s=5.0,
                description="Concrete bridge apron called asphalt.",
                recommended_spec_patch=QASpecPatch(
                    action="rewrite_vo_cue",
                    cue_id="cue01",
                    replacement_vo_text="Wide-open concrete.",
                    replacement_vo_text_ru="Широкий бетон.",
                ),
            )
        ],
    )
    res = apply_qa_patches_to_timeline_spec(proj / "timeline_spec.json", report.defects)
    updated_ns = json.loads((proj / "narration_scripts.json").read_text(encoding="utf-8"))
    # EN (TTS) was auto-healed, while RU (human VO) was protected from silent AI TTS overwrite!
    assert updated_ns["en"]["cue01"] == "Wide-open concrete."
    assert updated_ns["ru"]["cue01"] == "Широкий асфальт."
    assert (proj / "human_vo" / "voiceover_ru_cue01.wav").exists()
    assert any("rewrite_vo_cue_protected_human_vo" in a for a in res["actions"])
