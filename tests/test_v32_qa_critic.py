"""Fast (< 1s) unit tests for AGVS v3.2 Autonomous Closed-Loop Multimodal QA Critic (`agvs_core/qa_critic.py`).

Covers:
  - Pydantic v2 `QASpecPatch`, `QADefect`, `QAReport` schema validation & `google-genai` schema compatibility
  - Dynamic `gemini-4-carbon` model resolution & explicit override
  - Spoken-word + numeric speed/wattage claim extraction (`"twenty-nine miles an hour"`, `"450 watts"`, Russian metric)
  - Deterministic `0`-token audit across all 12 benchmark defect classes
  - Self-healing `apply_qa_patches_to_timeline_spec` monotonic patching across all defect actions
  - `run_multimodal_video_qa` Files API upload -> ACTIVE poll -> critique -> guaranteed `finally` remote delete
  - Closed-loop `run_autonomous_timeline_qa(..., max_iterations=3)` self-healing & `qa_audit_report.md` generation
"""

from __future__ import annotations

import array
import json
import math
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from PIL import Image

from agvs_core.qa_critic import (
    DEFAULT_HEALED_OUTRO_DUR_S,
    MAX_OUTRO_CREDIT_BULLETS,
    MAX_V3_CHARS_PER_PAGE,
    QADefect,
    QAReport,
    QASpecPatch,
    _measure_pcm_boundary_rms_jumps,
    _score_frame_road_cleanliness,
    apply_qa_patches_to_timeline_spec,
    extract_cited_telemetry_claims,
    main as qa_cli_main,
    resolve_qa_critic_model,
    run_autonomous_timeline_qa,
    run_deterministic_qa_audit,
    run_multimodal_video_qa,
)


def _make_synthetic_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create a synthetic defective project fixture exercising all 12 v3.2 benchmark defect classes."""
    proj_dir = tmp_path / "04_Project_Catalog" / "2026" / "2026-12-14_Synthetic_Ravens"
    overlays_dir = proj_dir / "overlays"
    overlays_dir.mkdir(parents=True, exist_ok=True)

    # Touch dummy bookends & split-screen files so attach_bookend_cuts_if_needed activates them
    (overlays_dir / "bookend_intro_4K.mp4").write_bytes(b"intro")
    (overlays_dir / "bookend_outro_4K.mp4").write_bytes(b"outro")
    (overlays_dir / "dualcam_hb_vs_wide_lean_4K.mp4").write_bytes(b"dualcam")
    (overlays_dir / ".bookends_hash").write_text("stale_hash", encoding="utf-8")
    (overlays_dir / ".dualcam_hb_vs_wide_lean_4K.sha256").write_text("stale_dc_hash", encoding="utf-8")

    manifest = {
        "project_name": proj_dir.name,
        "year_bucket": "2026",
        "media_inventory": [
            {
                "filename": "VIDEO_SWAP.MP4",
                "media_type": "video",
                "duration_s": 64.0,
                "creation_time_utc": "2026-12-14T21:34:20Z",
                "editorial": {"in_gpx_ride_window": True, "distance_km": 3.3, "speed_mph": 14.5},
                "continuous_roll_anchors": [
                    {"kind": "max_power_peak", "src_in_s": 40.0, "src_out_s": 48.0, "dur_s": 8.0, "metric_value": 220}
                ],
            },
            {
                "filename": "DJI_SPRINT.MP4",
                "media_type": "video",
                "duration_s": 160.0,
                "creation_time_utc": "2026-12-14T21:44:00Z",
                "editorial": {
                    "in_gpx_ride_window": True,
                    "distance_km": 8.4,
                    "speed_mph": 26.0,
                    "max_speed_mph": 29.2,
                    "max_speed_offset_s": 48.0,
                    "max_power_w": 450,
                    "max_power_offset_s": 48.0,
                },
                "continuous_roll_anchors": [
                    {"kind": "max_power_peak", "src_in_s": 46.0, "src_out_s": 51.0, "dur_s": 5.0, "metric_value": 450},
                    {"kind": "max_speed_peak", "src_in_s": 46.5, "src_out_s": 51.5, "dur_s": 5.0, "metric_value": 29.2},
                ],
            },
            {
                "filename": "VIDEO_SIDEWAYS.MP4",
                "media_type": "video",
                "duration_s": 155.0,
                "creation_time_utc": "2026-12-14T22:08:00Z",
                "editorial": {"in_gpx_ride_window": True, "distance_km": 18.2, "speed_mph": 0.5},
                "continuous_roll_anchors": [
                    {"kind": "whisper_speech_bookmark", "src_in_s": 125.0, "src_out_s": 145.0, "dur_s": 20.0, "label": "clean shade canopy"}
                ],
            },
            {
                "filename": "DJI_DUP_0017.MP4",
                "media_type": "video",
                "duration_s": 147.0,
                "creation_time_utc": "2026-12-14T22:20:00Z",
                "editorial": {"in_gpx_ride_window": True, "distance_km": 22.0, "speed_mph": 16.0},
            },
            {
                "filename": "DJI_DUP_0018.MP4",
                "media_type": "video",
                "duration_s": 220.0,
                "creation_time_utc": "2026-12-14T22:27:00Z",
                "editorial": {"in_gpx_ride_window": True, "distance_km": 24.3, "speed_mph": 15.0},
            },
            {
                "filename": "VIDEO_FINALE_NINA.MP4",
                "media_type": "video",
                "duration_s": 90.0,
                "creation_time_utc": "2026-12-14T22:53:00Z",
                "editorial": {"in_gpx_ride_window": True, "distance_km": 32.4, "speed_mph": 2.0},
                "transcript_segments": [
                    {"start_s": 1.5, "end_s": 10.0, "lang": "en", "text": "She is waving from the window!"},
                    {"start_s": 12.0, "end_s": 15.8, "lang": "ru", "text": "Привет! Прямо как на Майорке!"},
                    {"start_s": 16.5, "end_s": 20.4, "lang": "ru", "text": "Но отсюда не очень хорошо видно!"},
                ],
            },
        ],
    }
    manifest_path = proj_dir / "project_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    narration_scripts = {
        "en": {
            "cue_r3": (
                "Surging past twenty-nine miles an hour and four hundred fifty watts, "
                "I flew right underneath their wing shadows."
            )
        }
    }
    (proj_dir / "narration_scripts.json").write_text(json.dumps(narration_scripts), encoding="utf-8")

    spec: dict[str, Any] = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "bgm_track": "03_Audio_Library/01_Curated_BGM/01_Rolling_Cadence/180bpm_Confident_Dragonfly_ES_GRanEriksson.mp3",
        "bgm_tracks": [
            {
                "file": "03_Audio_Library/01_Curated_BGM/01_Rolling_Cadence/180bpm_Confident_Dragonfly_ES_GRanEriksson.mp3",
                "start_s": 0.0,
                "end_s": 120.0,  # Exceeds V1 total duration (~79.1s) -> trailing black / audio > video!
            }
        ],
        "bookends": {
            "enabled": True,
            "first_clip": "DJI_SPRINT.MP4",
            "intro_clip_start_s": 46.8,
            "last_clip": "DJI_DUP_0017.MP4",
            "outro_clip_start_s": 124.0,  # Duplicates Cut 7!
            "cast_credits": [
                "Alexander Komlik — Rider & Narrator",
                "Whitewater Levee Raven Colony — 6 Pacesetters",
                "Nina Komlik — Mallorca Window-Wave Guest Star",
            ],
            "steed_credit": "2021 Trek Émonda SLR 9 Di2 (743 W Peak)",
            "tech_credits": [
                "DJI Osmo Action 5 Pro & BleeqUP Rover",
                "Garmin Edge 1040 · Verified myWindsock Weather & CdA 0.245 Aero Report",
                "Epidemic Sound ('Dragonfly') & CreatorMix",
            ],
            "fuel_sponsors": "73F Coachella Sun · Ride-and-Ramble",
        },
        "dual_cam_composites": [
            {
                "output_file": "dualcam_hb_vs_wide_lean_4K.mp4",
                "mode": "split_screen",
                "source_a": "DJI_SPRINT.MP4",
                "src_in_a": 10.0,
                "source_b": "DJI_DUP_0018.MP4",
                "src_in_b": 40.5,
                "dur": 6.0,
                # Missing label_a / label_b ('HB · LOCKED' / 'WIDE · LEAN')!
            }
        ],
        "vo_cues": [
            {
                "id": "cue_r3",
                "start_s": 28.5,  # Sprint peak in Cut 3 is around ~15.2s -> > 13s lag!
                "max_dur_s": 8.0,
            }
        ],
        "live_subtitles": [
            {
                "start_s": 55.0,
                "end_s": 74.0,
                "spoken_lang": "en",
                "text": {
                    "en": "Hello! Just like at our Mallorca villa!",
                    "ru": "Привет! Прямо как на Майорке!",
                },
            }
        ],
        "boosted_dialogs": [
            {
                "cut_num": 2,
                "source": "VIDEO_SWAP.MP4",
                "src_in": 10.0,
                "dur": 8.0,
                "stem_file": "dialog_cut02_swap.wav",
                "filter": "highpass=f=150,loudnorm=I=-16,afade=t=in:st=0:d=0.025,afade=t=out:st=4.2:d=0.03",
            },
            {
                "cut_num": 6,
                "source": "VIDEO_SIDEWAYS.MP4",
                "src_in": 0.6,
                "dur": 12.0,
                "stem_file": "dialog_cut06_sideways.wav",
            },
            {
                "cut_num": 9,
                "source": "VIDEO_FINALE_NINA.MP4",
                "src_in": 1.2,
                "dur": 17.0,  # src_out = 18.2s -> chops mid-sentence [16.5..20.4s]!
                "stem_file": "dialog_cut09_nina.wav",
            },
        ],
        "cuts": [
            {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5, "a1_gain": -60.0},
            {"cut_num": 2, "source": "VIDEO_SWAP.MP4", "is_still": False, "src_in": 10.0, "dur": 8.0, "a1_gain": -60.0},
            {"cut_num": 3, "source": "DJI_SPRINT.MP4", "is_still": False, "src_in": 44.3, "dur": 8.0, "rotation_deg": 180.0, "a1_gain": -28.0},
            {"cut_num": 4, "source": "VIDEO_SWAP.MP4", "is_still": False, "src_in": 30.0, "dur": 1.2, "a1_gain": -28.0},  # < 2.0s flash cut!
            {"cut_num": 5, "source": "dualcam_hb_vs_wide_lean_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 6.0, "a1_gain": -60.0},
            {"cut_num": 6, "source": "VIDEO_SIDEWAYS.MP4", "is_still": False, "src_in": 0.6, "dur": 12.0, "a1_gain": -60.0},
            {"cut_num": 7, "source": "DJI_DUP_0017.MP4", "is_still": False, "src_in": 124.0, "dur": 4.5, "rotation_deg": 180.0, "a1_gain": -60.0},
            {"cut_num": 8, "source": "DJI_DUP_0018.MP4", "is_still": False, "src_in": 38.0, "dur": 4.5, "rotation_deg": 180.0, "a1_gain": -60.0},  # Overlaps dualcam B [40.5..46.5]!
            {"cut_num": 9, "source": "VIDEO_FINALE_NINA.MP4", "is_still": False, "src_in": 1.2, "dur": 17.0, "a1_gain": -60.0},
            {"cut_num": 10, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 4.5, "a1_gain": -60.0},  # 4.5 - 1.5 dip = 3.0s < 4.5s!
        ],
        "overlays": [
            {
                "kind": "translation_subtitle",
                "file": "sub_existing_bad.png",
                "start_s": 40.0,
                "dur_s": 5.0,
                "spoken_lang": "ru",
                "track": "V3",
                "max_chars_per_page": 95,  # > 48!
                "spoken": "И я делаю проездку-болталку!",
                # Missing 'english' translation tier!
            }
        ],
    }
    spec_path = proj_dir / "timeline_spec.json"
    spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")

    # Minimal `.fcproj` with a V3 vector `Graphic` item + 1.5s closing `dip_to_black` + `< 2.5s` BGM duck-pump spike
    ticks = 254016000000
    fcproj_doc = {
        "format": "filmcraft.project",
        "schema_version": 19,
        "view": {"active_sequence": 99},
        "project": {
            "items": {
                "50": {"id": 50, "kind": {"Graphic": {"width": 3840, "height": 2160}}},
                "99": {
                    "id": 99,
                    "kind": {
                        "Sequence": {
                            "video_tracks": [
                                {
                                    "id": 1,
                                    "items": [],
                                    "transitions": [
                                        {
                                            "id": 201,
                                            "to": None,
                                            "duration": int(1.5 * ticks),
                                            "effect": {"effect": "dip_to_black"},
                                        }
                                    ],
                                },
                                {"id": 2, "items": []},
                                {
                                    "id": 3,
                                    "items": [
                                        {
                                            "id": 301,
                                            "item": 50,
                                            "start": int(40.0 * ticks),
                                            "duration": int(5.0 * ticks),
                                        }
                                    ],
                                },
                            ],
                            "audio_tracks": [
                                {"id": 1, "items": []},
                                {
                                    "id": 2,
                                    "items": [
                                        {
                                            "id": 401,
                                            "start": 0,
                                            "source_in": 0,
                                            "duration": int(60.0 * ticks),
                                            "effects": [
                                                {
                                                    "effect": "volume",
                                                    "params": {
                                                        "level": {
                                                            "keyframes": [
                                                                {"time": int(10.0 * ticks), "value": {"Float": -11.5}},
                                                                {"time": int(10.8 * ticks), "value": {"Float": 0.0}},
                                                                {"time": int(11.6 * ticks), "value": {"Float": -11.5}},
                                                                {"time": int(20.0 * ticks), "value": {"Float": -11.5}},
                                                            ]
                                                        }
                                                    },
                                                }
                                            ],
                                        }
                                    ],
                                },
                            ],
                        }
                    },
                },
            }
        },
    }
    (proj_dir / f"{proj_dir.name}.fcproj").write_text(json.dumps(fcproj_doc), encoding="utf-8")
    return proj_dir, spec_path, manifest_path


def test_pydantic_v2_qa_report_schema_and_google_genai_compat():
    rep = QAReport(
        passed=True,  # Validator must override to False because P0/P1 exist!
        defects=[
            QADefect(
                severity="P0",
                start_s=216.0,
                end_s=222.9,
                defect_type="sideways_camera_90deg",
                description="Off-head glasses hung 90 degrees sideways staring at bicycle fork",
                recommended_spec_patch=QASpecPatch(action="cover_cut_video", cut_num=23),
            ),
            QADefect(
                severity="P1",
                start_s=139.0,
                end_s=145.0,
                defect_type="vo_telemetry_peak_drift",
                description="VO sprint claim lags peak by 9s",
                recommended_spec_patch=QASpecPatch(action="shift_vo_cue", cue_id="cue_r3", new_start_s=129.0),
            ),
            QADefect(
                severity="P2",
                start_s=10.0,
                end_s=12.0,
                defect_type="minor_framing_note",
                description="Advisory note only",
            ),
        ],
    )
    assert rep.p0_count == 1
    assert rep.p1_count == 1
    assert rep.p2_count == 1
    assert rep.p3_count == 0
    assert rep.passed is False

    clean_rep = QAReport(
        defects=[
            QADefect(severity="P2", start_s=1.0, end_s=2.0, defect_type="advisory", description="P2 does not block gate")
        ]
    )
    assert clean_rep.p0_count == 0
    assert clean_rep.p1_count == 0
    assert clean_rep.passed is True

    # Verify google-genai Structured Outputs schema transformer compatibility
    from google.genai import _transformers

    schema = _transformers.t_schema(None, QAReport)
    assert "defects" in schema.properties
    assert "passed" in schema.properties


def test_resolve_qa_critic_model_dynamic_discovery_and_override(monkeypatch: pytest.MonkeyPatch):
    import agvs_core.qa_critic as qc

    monkeypatch.setattr(qc, "_CACHED_RESOLVED_MODEL_ID", None)
    monkeypatch.delenv("AGVS_QA_CRITIC_MODEL", raising=False)

    assert resolve_qa_critic_model(model="models/gemini-4-carbon-custom") == "gemini-4-carbon-custom"

    mock_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [
                SimpleNamespace(name="models/gemini-3.8-flash"),
                SimpleNamespace(name="models/gemini-4-carbon"),
            ]
        )
    )
    assert resolve_qa_critic_model(client=mock_client) == "gemini-4-carbon"


def test_extract_cited_telemetry_claims_digits_and_spoken_words():
    en_words = "Surging past twenty-nine miles an hour and four hundred fifty watts, I flew underneath them."
    assert extract_cited_telemetry_claims(en_words) == {"speed_mph": 29.0, "power_w": 450.0}

    en_digits = "Hitting 29.2 mph at 450 W down the CV Link levee!"
    assert extract_cited_telemetry_claims(en_digits) == {"speed_mph": 29.2, "power_w": 450.0}

    ru_words = "Разогнавшись до сорока семи километров в час и четырёхсот пятидесяти ватт, я пронёсся под ними."
    ru_claims = extract_cited_telemetry_claims(ru_words)
    assert 28.8 <= ru_claims["speed_mph"] <= 29.5
    assert ru_claims["power_w"] == 450.0


def test_deterministic_qa_audit_detects_all_benchmark_defect_classes(tmp_path: Path):
    proj_dir, _, _ = _make_synthetic_project(tmp_path)
    defects = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    found_types = {d.defect_type for d in defects}

    expected_types = {
        "audio_exceeds_v1_duration",
        "shortened_outro_credits_hold",
        "premature_dialog_afade_chop",
        "outdoor_wind_roar_legacy_filter",
        "bgm_duck_pumping_gap",
        "v3_shrinking_vector_card",
        "v3_max_chars_exceeded",
        "v3_missing_bilingual_tier",
        "uncaptioned_foreign_a1_speech",
        "mid_word_a1_cut_chop",
        "flash_cut_lt_2s",
        "vo_telemetry_peak_drift",
        "duplicate_source_subclip",
        "missing_split_screen_labels",
        "outro_credits_exceed_6_bullets",
    }
    assert expected_types.issubset(found_types), f"Missing defect detectors: {expected_types - found_types}"


def test_pcm_boundary_rms_jump_and_frame_cleanliness_scoring(tmp_path: Path):
    # 1. Test instantaneous > 9 dB A1 boundary RMS jump detector on synthetic 16-bit PCM WAV
    wav_p = tmp_path / "camera_audio_master.wav"
    sr = 16000
    samples = array.array("h")
    # Cut 1 (0..1.0s): quiet -28 dBFS tone; Cut 2 (1.0..2.0s): sudden -6 dBFS wind roar (+22 dB jump!)
    for i in range(sr):
        samples.append(int(1200 * math.sin(2 * math.pi * 220 * i / sr)))
    for i in range(sr):
        samples.append(int(16000 * math.sin(2 * math.pi * 220 * i / sr)))
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())

    cuts_win = [
        {"cut_num": 1, "source": "a.mp4", "start_s": 0.0, "end_s": 1.0, "dur": 1.0, "a1_gain": -12.0},
        {"cut_num": 2, "source": "b.mp4", "start_s": 1.0, "end_s": 2.0, "dur": 1.0, "a1_gain": -12.0},
    ]
    jumps = _measure_pcm_boundary_rms_jumps(wav_p, cuts_win, bd_by_cut={})
    assert len(jumps) == 1
    assert jumps[0][0] == 2
    assert jumps[0][2] > 18.0

    # 2. Test frame cleanliness scorer: blurry finger blob << upright blue-sky horizon road
    blur_finger = Image.new("RGB", (160, 90), (95, 55, 52))
    upright_road = Image.new("RGB", (160, 90), (140, 135, 125))
    for y in range(30):
        for x in range(160):
            upright_road.putpixel((x, y), (65 + (x % 17), 145 + (y % 11), 235))
    for y in range(30, 90):
        for x in range(160):
            val = 120 + ((x * 7 + y * 13) % 45)
            upright_road.putpixel((x, y), (val, val - 5, val - 10))
    assert _score_frame_road_cleanliness(upright_road) > _score_frame_road_cleanliness(blur_finger) + 80.0


def test_apply_qa_patches_heals_all_12_defect_classes_monotonically(tmp_path: Path):
    proj_dir, spec_path, manifest_path = _make_synthetic_project(tmp_path)
    det_defects = run_deterministic_qa_audit(proj_dir, run_media_probes=False)

    # Inject multimodal visual defects (90-deg sideways @ Cut 6, fingers/gravel occlusion @ Cut 2)
    mm_defects = [
        QADefect(
            severity="P0",
            start_s=3.5,
            end_s=11.5,
            defect_type="lens_occlusion_fingers_gravel",
            description="9s gravel and fingers covering lens during magnetic swap",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(action="cover_cut_video", cut_num=2),
        ),
        QADefect(
            severity="P0",
            start_s=26.7,
            end_s=38.7,
            defect_type="sideways_90deg_orientation",
            description="Off-head glasses hung 90-deg sideways staring at fork",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(action="cover_cut_video", cut_num=6),
        ),
    ]

    res = apply_qa_patches_to_timeline_spec(
        spec_path=spec_path,
        defects=det_defects + mm_defects,
        manifest_path=manifest_path,
    )
    assert res["spec_mutated"] is True
    assert res["applied_count"] >= 10

    healed = json.loads(spec_path.read_text(encoding="utf-8"))

    # 1. Sub-2.0s flash cut dropped & cuts renumbered monotonically 1..N; live A1 dialogue cuts preserved!
    assert all(float(c["dur"]) >= 2.0 for c in healed["cuts"])
    assert [c["cut_num"] for c in healed["cuts"]] == list(range(1, len(healed["cuts"]) + 1))

    # 2. Cut 2 (occlusion) & Cut 5 (formerly Cut 6 sideways) shifted V1 `src_in` to clean windows while preserving boosted_dialogs!
    cut_swap = next(c for c in healed["cuts"] if c["source"] == "VIDEO_SWAP.MP4")
    assert cut_swap["src_in"] != 10.0
    bd_swap = next(b for b in healed["boosted_dialogs"] if b["stem_file"] == "dialog_cut02_swap.wav")
    assert bd_swap["src_in"] == 10.0  # Spoken A1 sentence untouched!
    assert "filter" not in bd_swap  # Legacy 150Hz / premature afade sanitized!

    cut_sideways = next(c for c in healed["cuts"] if c["source"] == "VIDEO_SIDEWAYS.MP4")
    assert cut_sideways["src_in"] == 125.0  # Moved to clean upright shade-canopy anchor!

    # 3. Finale Nina cut extended to >= 0.50s silence valley past 20.4s (`dur >= 19.85s`)
    cut_nina = next(c for c in healed["cuts"] if c["source"] == "VIDEO_FINALE_NINA.MP4")
    assert cut_nina["src_in"] + cut_nina["dur"] >= 20.85

    # 4. Closing bookend_outro extended to 5.5s & credits trimmed to <= 6 bullets without myWindsock/CdA
    assert healed["cuts"][-1]["dur"] == DEFAULT_HEALED_OUTRO_DUR_S
    bk = healed["bookends"]
    total_bullets = (
        len(bk.get("cast_credits", []))
        + (1 if bk.get("steed_credit") else 0)
        + len(bk.get("tech_credits", []))
        + (1 if bk.get("fuel_sponsors") else 0)
    )
    assert total_bullets <= MAX_OUTRO_CREDIT_BULLETS
    assert "mywindsock" not in json.dumps(bk).lower()
    assert "cda" not in json.dumps(bk).lower()

    # 5. bgm_tracks clamped strictly to total_v1_dur_s
    total_v1 = round(sum(float(c["dur"]) for c in healed["cuts"]), 2)
    assert healed["bgm_tracks"][-1]["end_s"] == total_v1

    # 6. VO cue_r3 shifted from 28.5s to align within <= 3.0s of sprint peak (~15.2s)
    vo_r3 = healed["vo_cues"][0]
    assert 12.0 <= vo_r3["start_s"] <= 18.0

    # 7. Split-screen per-panel labels stamped & cache hash invalidated
    dc = healed["dual_cam_composites"][0]
    assert dc["label_a"] == "HB · LOCKED"
    assert dc["label_b"] == "WIDE · LEAN"
    assert not (proj_dir / "overlays" / ".dualcam_hb_vs_wide_lean_4K.sha256").exists()

    # 8. Duplicates resolved (Cut 8 moved off [38.0..42.5] overlap with dualcam [40.5..46.5]; outro moved off 124.0)
    cut_0018 = next(c for c in healed["cuts"] if c["source"] == "DJI_DUP_0018.MP4")
    assert cut_0018["src_in"] >= 47.0 or cut_0018["src_in"] + cut_0018["dur"] <= 40.0
    assert healed["bookends"]["outro_clip_start_s"] != 124.0

    # 9. Foreign Russian V3 bilingual card added & max_chars_per_page capped at <= 48
    v3_cards = [ov for ov in healed["overlays"] if ov.get("kind") == "translation_subtitle"]
    assert len(v3_cards) >= 2
    assert all(int(ov.get("max_chars_per_page", 48)) <= MAX_V3_CHARS_PER_PAGE for ov in v3_cards)
    assert all(ov.get("english") for ov in v3_cards if ov.get("spoken_lang") == "ru")

    # Replace stale mock `.fcproj` with a clean rebuilt `.fcproj` stub and re-audit -> 0 P0 & 0 P1!
    (proj_dir / f"{proj_dir.name}.fcproj").unlink()
    remaining = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    assert [d for d in remaining if d.severity in ("P0", "P1")] == []


def test_multimodal_video_qa_files_api_lifecycle_and_finally_cleanup(tmp_path: Path):
    proxy = tmp_path / "demo_qa_proxy.mp4"
    proxy.write_bytes(b"fake_mp4")

    deleted_names: list[str] = []
    poll_calls = 0

    def _mock_get(name: str):
        nonlocal poll_calls
        poll_calls += 1
        return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

    mock_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [SimpleNamespace(name="models/gemini-4-carbon")],
            generate_content=lambda **kwargs: SimpleNamespace(
                text=QAReport(
                    defects=[
                        QADefect(
                            severity="P1",
                            start_s=12.0,
                            end_s=15.0,
                            defect_type="badge_collision",
                            description="Badge overlaps rider face",
                            recommended_spec_patch=QASpecPatch(action="rebuild_overlay"),
                        )
                    ],
                    summary="Detected 1 P1 badge overlap.",
                ).model_dump_json()
            ),
        ),
        files=SimpleNamespace(
            upload=lambda file: SimpleNamespace(name="files/abc123xyz", state=SimpleNamespace(name="PROCESSING")),
            get=_mock_get,
            delete=lambda name: deleted_names.append(name),
        ),
    )

    rep = run_multimodal_video_qa(proxy, client=mock_client, poll_interval_s=0.001)
    assert poll_calls == 1
    assert deleted_names == ["files/abc123xyz"]
    assert rep.model_used == "gemini-4-carbon"
    assert rep.p1_count == 1
    assert rep.defects[0].source == "multimodal"
    assert rep.passed is False

    # Verify `finally` deletes remote file even when `generate_content` raises an error!
    deleted_names.clear()
    failing_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [SimpleNamespace(name="models/gemini-4-carbon")],
            generate_content=MagicMock(side_effect=RuntimeError("Simulated API error")),
        ),
        files=SimpleNamespace(
            upload=lambda file: SimpleNamespace(name="files/fail999", state=SimpleNamespace(name="ACTIVE")),
            get=_mock_get,
            delete=lambda name: deleted_names.append(name),
        ),
    )
    with pytest.raises(RuntimeError, match="Simulated API error"):
        run_multimodal_video_qa(proxy, client=failing_client, poll_interval_s=0.001)
    assert deleted_names == ["files/fail999"]


def test_closed_loop_run_autonomous_timeline_qa_self_heals_and_writes_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import agvs_core.qa_critic as qc

    proj_dir, _, _ = _make_synthetic_project(tmp_path)
    (proj_dir / "full_audio_en.m4a").write_bytes(b"audio")
    fake_proxy = tmp_path / "proxy.mp4"
    fake_proxy.write_bytes(b"proxy")

    rebuilds = 0

    def _fake_rebuild(p_dir: Path, allow_used_music: bool) -> None:
        nonlocal rebuilds
        rebuilds += 1
        # Simulate rebuilt clean `.fcproj` without legacy V3 Graphic or 1.5s dip
        (p_dir / f"{p_dir.name}.fcproj").write_text(
            json.dumps({"format": "filmcraft.project", "project": {"items": {}}, "view": {}}),
            encoding="utf-8",
        )

    monkeypatch.setattr(qc, "render_qa_review_proxy", lambda p, edition="en": fake_proxy)
    monkeypatch.setattr(qc, "_invoke_timeline_rebuild", _fake_rebuild)
    monkeypatch.setattr(qc, "_check_ffmpeg_decode_errors", lambda *a, **k: [])
    monkeypatch.setattr(qc, "_check_first_frame_is_keyframe", lambda *a, **k: True)
    monkeypatch.setattr(qc, "_check_bookend_polaroid_motion", lambda *a, **k: True)
    monkeypatch.setattr(qc, "_probe_stream_durations", lambda *a, **k: (75.0, 75.0))
    monkeypatch.setattr(qc, "_detect_trailing_black_eof", lambda *a, **k: None)

    mm_call_idx = 0

    def _fake_mm_qa(*args, **kwargs) -> QAReport:
        nonlocal mm_call_idx
        mm_call_idx += 1
        if mm_call_idx == 1:
            return QAReport(
                model_used="gemini-4-carbon",
                summary="Pass 1 found sideways clip.",
                defects=[
                    QADefect(
                        severity="P0",
                        start_s=26.7,
                        end_s=38.7,
                        defect_type="sideways_90deg_orientation",
                        description="Sideways clip at Cut 6",
                        source="multimodal",
                        recommended_spec_patch=QASpecPatch(action="cover_cut_video", cut_num=6),
                    )
                ],
            )
        return QAReport(model_used="gemini-4-carbon", summary="Pass 2 clean broadcast sign-off.", defects=[])

    monkeypatch.setattr(qc, "run_multimodal_video_qa", _fake_mm_qa)

    rc = qa_cli_main([str(proj_dir), "--max-iterations", "3"])
    assert rc == 0
    assert rebuilds == 1
    assert mm_call_idx == 2

    report_md = proj_dir / "qa_audit_report.md"
    assert report_md.exists()
    md_text = report_md.read_text(encoding="utf-8")
    assert "PASSED (`P0=0, P1=0`)" in md_text
    assert "| 1 |" in md_text
    assert "| 2 | 0 | 0 |" in md_text

    # Re-entrancy guard prevents infinite recursion if build_project_timeline invokes run_autonomous_timeline_qa
    qc._ACTIVE_QA_PROJECTS.add(str(proj_dir.resolve()))
    try:
        reentrant_rep = run_autonomous_timeline_qa(proj_dir)
        assert reentrant_rep.passed is True
    finally:
        qc._ACTIVE_QA_PROJECTS.discard(str(proj_dir.resolve()))


def test_multicut_visual_span_expansion_rotate_cut_and_proxy_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import agvs_core.qa_critic as qc

    proj_dir, spec_path, manifest_path = _make_synthetic_project(tmp_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    # Two adjacent cuts [3.5..11.5s] and [11.5..19.5s]; one single Gemini defect [8.0..16.5s] spans both!
    spec["cuts"] = [
        {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5, "a1_gain": -60.0},
        {"cut_num": 2, "source": "VIDEO_SWAP.MP4", "is_still": False, "src_in": 10.0, "dur": 8.0, "a1_gain": -60.0},
        {"cut_num": 3, "source": "VIDEO_SIDEWAYS.MP4", "is_still": False, "src_in": 0.6, "dur": 8.0, "a1_gain": -60.0},
        {"cut_num": 4, "source": "DJI_DUP_0017.MP4", "is_still": False, "src_in": 10.0, "dur": 5.0, "rotation_deg": 0.0, "a1_gain": -60.0},
        {"cut_num": 5, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5, "a1_gain": -60.0},
    ]
    spec["boosted_dialogs"] = [
        {"cut_num": 2, "source": "VIDEO_SWAP.MP4", "src_in": 10.0, "dur": 8.0, "stem_file": "d2.wav"},
        {"cut_num": 3, "source": "VIDEO_SIDEWAYS.MP4", "src_in": 0.6, "dur": 8.0, "stem_file": "d3.wav"},
    ]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    span_defects = [
        QADefect(
            severity="P0",
            start_s=8.0,
            end_s=16.5,
            defect_type="lens_occlusion_and_sideways_span",
            description="Single multimodal span overlapping both Cut 2 and Cut 3",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(action="cover_cut_video", cut_num=2),
        ),
        QADefect(
            severity="P0",
            start_s=19.5,
            end_s=24.5,
            defect_type="upside_down_180",
            description="Inverted front mount B-roll cut needing 180-deg rotation",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(action="rotate_cut", cut_num=4, rotation_deg=180.0),
        ),
    ]
    apply_qa_patches_to_timeline_spec(spec_path, span_defects, manifest_path=manifest_path)
    healed = json.loads(spec_path.read_text(encoding="utf-8"))
    assert healed["cuts"][1]["src_in"] != 10.0  # Cut 2 healed
    assert healed["cuts"][2]["src_in"] == 125.0  # Cut 3 ALSO healed in same pass!
    assert healed["cuts"][3]["rotation_deg"] == 180.0  # Cut 4 rotated 180 deg!

    # Test render_qa_review_proxy 1280x720 h264_videotoolbox command assembly without real encoding
    recorded_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs):
        recorded_cmds.append(list(cmd))
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"mock_mp4")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(qc, "_select_video_encoder", lambda _ff: ["-c:v", "h264_videotoolbox", "-b:v", "2600k"])
    monkeypatch.setattr(qc.subprocess, "run", _fake_run)
    (proj_dir / "full_audio_en.m4a").write_bytes(b"mock_audio")

    out_proxy = tmp_path / "cache" / f"{proj_dir.name}_qa_proxy.mp4"
    produced = qc.render_qa_review_proxy(proj_dir, edition="en", output_mp4=out_proxy, max_workers=2)
    assert produced == out_proxy
    assert out_proxy.exists()
    flat_cmds = [" ".join(c) for c in recorded_cmds]
    assert any("h264_videotoolbox" in s and "w=1280:h=720" in s for s in flat_cmds) or any(
        "h264_videotoolbox" in s and "1280:720" in s for s in flat_cmds
    )
    assert any("full_audio_en.m4a" in s and "-shortest" not in s for s in flat_cmds)


def test_real_ffmpeg_render_qa_review_proxy_with_still_and_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Execute `render_qa_review_proxy` end-to-end with real `ffmpeg` on a still `.jpg`, video `.mp4`, and `.png` overlay."""
    import subprocess as real_sp
    import agvs_core.qa_critic as qc
    from agvs_core.config import find_binary

    ffmpeg_bin = find_binary("ffmpeg")
    ffprobe_bin = find_binary("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed")

    hot_root = tmp_path / "Movies"
    monkeypatch.setenv("HOT_MEDIA_DIR", str(hot_root))
    monkeypatch.setenv("FILMCRAFT_CACHE_DIR", str(tmp_path / "Cache"))
    # Force fast libx264 ultrafast so the real-ffmpeg unit test finishes in ~0.25s without GPU warmup overhead
    monkeypatch.setattr(qc, "_select_video_encoder", lambda _ff: ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28"])

    proj_dir = tmp_path / "04_Project_Catalog" / "2026" / "2026-12-14_Real_Proxy_Smoke"
    overlays_dir = proj_dir / "overlays"
    raw_dir = hot_root / "2026" / proj_dir.name
    overlays_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    # 1. Synthetic still JPEG (640x480 4:3 to exercise full-bleed scale + animated x/y Ken Burns crop)
    still_jpg = raw_dir / "IMG_STILL.JPG"
    Image.new("RGB", (640, 480), (60, 140, 220)).save(still_jpg, "JPEG")

    # 2. Synthetic RGBA overlay PNG
    badge_png = overlays_dir / "badge_test.png"
    Image.new("RGBA", (320, 180), (184, 58, 42, 180)).save(badge_png, "PNG")

    # 3. Synthetic 0.3s MP4 video clip + 0.7s WAV audio mix
    clip_mp4 = raw_dir / "VIDEO_CLIP.MP4"
    real_sp.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-t", "0.4", "-i", "color=c=forestgreen:s=320x180:r=30",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(clip_mp4),
        ],
        check=True,
        capture_output=True,
    )
    wav_mix = proj_dir / "full_audio_en.wav"
    samples = array.array("h", [0] * int(16000 * 0.7))
    with wave.open(str(wav_mix), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(samples.tobytes())

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "bgm_track": "03_Audio_Library/01_Curated_BGM/01_Rolling_Cadence/demo.mp3",
        "cuts": [
            {"cut_num": 1, "source": "IMG_STILL.JPG", "is_still": True, "dur": 0.4, "a1_gain": -60.0},
            {"cut_num": 2, "source": "VIDEO_CLIP.MP4", "is_still": False, "src_in": 0.0, "dur": 0.3, "rotation_deg": 180.0, "a1_gain": -60.0},
        ],
        "overlays": [
            {"kind": "character_badge", "file": "badge_test.png", "start_s": 0.05, "dur_s": 0.5}
        ],
    }
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")

    out_mp4 = tmp_path / "Cache" / f"{proj_dir.name}_qa_proxy.mp4"
    rendered = qc.render_qa_review_proxy(proj_dir, edition="en", output_mp4=out_mp4, max_workers=2)
    assert rendered.exists() and rendered.stat().st_size > 1000

    probe = json.loads(
        real_sp.check_output(
            [ffprobe_bin, "-v", "error", "-show_entries", "stream=codec_type,width,height", "-of", "json", str(rendered)]
        ).decode("utf-8")
    )
    v_streams = [s for s in probe["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in probe["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1 and (v_streams[0]["width"], v_streams[0]["height"]) == (1280, 720)
    assert len(a_streams) == 1


def test_non_lexical_whisper_tokens_never_trigger_mid_word_chop(tmp_path: Path):
    """Regression test: non-lexical whisper tokens (`'-'`, `'[blank_audio]'`, punctuation) must NEVER flag `mid_word_a1_cut_chop`."""
    from agvs_core.qa_critic import _is_lexical_speech_text

    for junk in ("-", " - ", "--", "...", "[blank_audio]", "(wind blowing)", "*cough*", "♪", "!", "a"):
        assert _is_lexical_speech_text(junk) is False
    assert _is_lexical_speech_text("Just like Mallorca.") is True
    assert _is_lexical_speech_text("Привет!") is True

    proj_dir, spec_path, manifest_path = _make_synthetic_project(tmp_path)
    man = json.loads(manifest_path.read_text(encoding="utf-8"))
    for m in man["media_inventory"]:
        if m["filename"] == "VIDEO_FINALE_NINA.MP4":
            # Last real word ends cleanly at 25.00s (0.71s before src_out=25.71s), while non-lexical "-" spans [25.24..27.24s]!
            m["transcript_segments"] = [
                {"start_s": 22.14, "end_s": 25.00, "lang": "en", "text": "Just like Mallorca."},
                {"start_s": 25.24, "end_s": 27.24, "lang": "en", "text": "-"},
                {"start_s": 25.30, "end_s": 26.90, "lang": "ru", "text": "[blank_audio]"},
            ]
    manifest_path.write_text(json.dumps(man), encoding="utf-8")

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    for c in spec["cuts"]:
        if c["source"] == "VIDEO_FINALE_NINA.MP4":
            c["src_in"] = 1.2
            c["dur"] = 24.51  # src_out = 25.71s -> inside 2.00s silence valley!
    for bd in spec["boosted_dialogs"]:
        if bd["source"] == "VIDEO_FINALE_NINA.MP4":
            bd["src_in"] = 1.2
            bd["dur"] = 24.51
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    defects = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    assert not [d for d in defects if d.defect_type == "mid_word_a1_cut_chop"]
    assert not [d for d in defects if d.defect_type == "uncaptioned_foreign_a1_speech"]


def test_compress_credits_balances_parens_and_preserves_fuel_sponsors_and_950k_proxy(
    monkeypatch: pytest.MonkeyPatch,
):
    """Regression test (#27): strip myWindsock/CdA clauses without orphan `)` or `· Погода`, preserve `fuel_sponsors`, and use 950k proxy."""
    import agvs_core.qa_critic as qc
    from agvs_core.qa_critic import _compress_credits_in_spec

    bk_cfg = {
        "enabled": True,
        "cast_credits": [
            "Alexander Komlik — Rider, 'Ride-and-Ramble' Narrator & Dual-Cam Tester",
            "The Whitewater Levee Raven Colony — 6 Pacesetters Banking at 29.2 MPH",
            "Nina Komlik — Mallorca Window-Wave Guest Star at the Finish",
        ],
        "cast_credits_ru": [
            "Александр Комлик — Велогонщик, автор «проездки-болталки» и оператор 2 камер",
            "Стая воронов на дамбе Уайтуотер — 6 крылатых соперников на скорости 47 км/ч",
            "Нина Комлик — Приветствие из окна по майоркинской традиции на финише",
        ],
        "steed_credit": "2021 Trek Émonda SLR 9 Di2 (Shimano FC-R9100-P · 743 W Peak Power)",
        "steed_credit_ru": "2021 Trek Émonda SLR 9 Di2 (мощемер FC-R9100-P · пик 743 Вт)",
        "tech_credits": [
            "DJI Osmo Action 5 Pro (180° Post-Rotated 4K30 + Mic Mini) & BleeqUP Rover (95 Mbps)",
            "Garmin Edge 1040 · Verified myWindsock Weather (73°F / 23°C Desert Sun)",
            "Epidemic Sound ('Dragonfly', 'Get Back In The Game') & CreatorMix ('Ringer Off')",
        ],
        "tech_credits_ru": [
            "DJI Osmo Action 5 Pro (4K30 + Mic Mini) и очки BleeqUP Rover (95 Мбит/с)",
            "Га́рмин Edge 1040 · Погода myWindsock (+23°C, декабрьское солнце)",
            "Саундтрек Epidemic Sound ('Dragonfly', 'Get Back In The Game') и 'Ringer Off'",
        ],
        "fuel_sponsors": "73°F Coachella Sun · Tribute to Mikhail Portnov's 'Gulyalka-Boltalka'",
        "fuel_sponsors_ru": "+23°C солнца Коачеллы · По аналогии с «гулялкой-болталкой» Михаила Портнова",
    }

    assert _compress_credits_in_spec(bk_cfg, max_bullets=6) is True

    # Locality-true fuel_sponsors & fuel_sponsors_ru MUST be preserved (never deleted)!
    assert "Coachella Sun" in bk_cfg["fuel_sponsors"]
    assert "солнца Коачеллы" in bk_cfg["fuel_sponsors_ru"]

    for sfx in ("", "_ru"):
        all_lines = (
            list(bk_cfg[f"cast_credits{sfx}"])
            + [bk_cfg[f"steed_credit{sfx}"]]
            + list(bk_cfg[f"tech_credits{sfx}"])
            + [bk_cfg[f"fuel_sponsors{sfx}"]]
        )
        assert len(all_lines) <= 6
        for ln in all_lines:
            assert ln.count("(") == ln.count(")"), f"Unmatched parentheses in credit bullet: {ln!r}"
            assert "mywindsock" not in ln.lower()
            assert not ln.endswith("Погода")
            assert not ln.endswith("Verified")

    # Verify default h264_videotoolbox proxy bitrate is 950k (~45 MB for 6m proxy)
    monkeypatch.setattr(qc.subprocess, "check_output", lambda *a, **k: b" V..... h264_videotoolbox ")
    assert qc._select_video_encoder("ffmpeg") == ["-c:v", "h264_videotoolbox", "-b:v", "950k"]


def test_relative_fcproj_overlay_paths_4k_vector_badge_cache_and_dns_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression test (#34): resolve portable relative `.fcproj` overlay paths, enforce 4K (3840x2160) vector badge cache, and retry transient DNS `[Errno 8]`."""
    import agvs_core.qa_critic as qc
    import agvs_core.vintage_cards as vc

    cache_root = tmp_path / "Cache"
    monkeypatch.setenv("FILMCRAFT_CACHE_DIR", str(cache_root))

    proj_dir = tmp_path / "04_Project_Catalog" / "2026" / "2026-12-14_RelPath_Proxy_Test"
    overlays_dir = proj_dir / "overlays"
    hud_dir = overlays_dir / "live_hud"
    hud_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = tmp_path / "Raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    # 1. Create relative overlay PNGs under proj_dir/overlays/...
    sub_png = overlays_dir / "sub_cut35_boltalka_ru_p01_en.png"
    map_png = overlays_dir / "map_01_whitewater.png"
    hud_png = hud_dir / "hud_0332.png"
    for p in (sub_png, map_png, hud_png):
        Image.new("RGBA", (64, 36), (255, 255, 255, 200)).save(p, "PNG")

    # 2. Seed a stale 1280x720 oversized badge PNG in cache -> must be evicted and re-rendered at (3840, 2160)!
    vec_cache = cache_root / "qa_proxy_overlays" / proj_dir.name
    vec_cache.mkdir(parents=True, exist_ok=True)
    stale_badge = vec_cache / "badge_01_test.png"
    Image.new("RGBA", (1280, 720), (255, 0, 0, 128)).save(stale_badge, "PNG")

    recorded_canvas_sizes: list[tuple[int, int]] = []

    def _fake_render_declarative_overlays(overlays_list, out_dir, **kwargs):
        cs = tuple(kwargs.get("canvas_size", (0, 0)))
        recorded_canvas_sizes.append(cs)
        for ov in overlays_list:
            fn = str(ov["file"])
            Image.new("RGBA", cs, (20, 30, 40, 220)).save(Path(out_dir) / fn, "PNG")
            Image.new("RGBA", cs, (20, 30, 40, 220)).save(
                Path(out_dir) / f"{Path(fn).stem}_ru{Path(fn).suffix}", "PNG"
            )
        return []

    monkeypatch.setattr(vc, "render_declarative_overlays", _fake_render_declarative_overlays)

    spec = {
        "project_name": proj_dir.name,
        "overlays": [
            {"kind": "character_badge", "file": "badge_01_test.png", "start_s": 4.1, "dur_s": 3.6},
            {"kind": "translation_subtitle", "file": "sub_cut35_boltalka_ru_p01_en.png", "start_s": 331.8, "dur_s": 6.0},
        ],
    }

    ensured_vec_dir = qc._ensure_vector_badge_pngs_for_proxy(
        proj_dir, raw_dir, overlays_dir, spec, cuts_windows=[], edition="en"
    )
    assert recorded_canvas_sizes == [(3840, 2160)]
    with Image.open(ensured_vec_dir / "badge_01_test.png") as im:
        assert im.size == (3840, 2160)

    # 3. Build portable `.fcproj` storing relative `overlays/...` paths + vector `Graphic` item
    ticks = qc.TICKS_PER_SEC
    fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"
    fcproj_doc = {
        "view": {"active_sequence": "seq1"},
        "project": {
            "items": {
                "seq1": {
                    "kind": {
                        "Sequence": {
                            "video_tracks": [
                                {"items": []},  # V1
                                {
                                    "items": [
                                        {"item": "g_badge", "start": int(4.1 * ticks), "duration": int(3.6 * ticks)},
                                        {"item": "m_map", "start": int(86.8 * ticks), "duration": int(4.2 * ticks)},
                                    ]
                                },  # V2
                                {
                                    "items": [
                                        {"item": "m_sub", "start": int(331.8 * ticks), "duration": int(6.0 * ticks)},
                                    ]
                                },  # V3
                                {
                                    "items": [
                                        {"item": "m_hud", "start": int(332.0 * ticks), "duration": int(1.0 * ticks)},
                                    ]
                                },  # V4
                            ]
                        }
                    }
                },
                "g_badge": {"kind": {"Graphic": {"layers": []}}},
                "m_map": {"kind": {"Media": {"media": {"File": {"path": "overlays/map_01_whitewater.png"}}}}},
                "m_sub": {"kind": {"Media": {"media": {"File": {"path": "overlays/sub_cut35_boltalka_ru_p01_en.png"}}}}},
                "m_hud": {"kind": {"Media": {"media": {"File": {"path": "overlays/live_hud/hud_0332.png"}}}}},
            }
        },
    }
    fcproj_path.write_text(json.dumps(fcproj_doc), encoding="utf-8")

    # Run from an unrelated CWD (`tmp_path`) to prove relative resolution never depends on `os.getcwd()`
    monkeypatch.chdir(tmp_path)
    evs_en = qc._collect_proxy_overlay_events(proj_dir, overlays_dir, ensured_vec_dir, fcproj_path, spec, "en")
    resolved_names_en = [e["path"].name for e in evs_en]
    assert resolved_names_en == [
        "badge_01_test.png",
        "map_01_whitewater.png",
        "sub_cut35_boltalka_ru_p01_en.png",
        "hud_0332.png",
    ]
    evs_ru = qc._collect_proxy_overlay_events(proj_dir, overlays_dir, ensured_vec_dir, fcproj_path, spec, "ru")
    assert evs_ru[0]["path"].name == "badge_01_test_ru.png"

    # 4. Transient DNS `[Errno 8]` retry across upload / get / generate_content + delete
    proxy_mp4 = tmp_path / "dns_retry_proxy.mp4"
    proxy_mp4.write_bytes(b"fake_proxy_bytes")
    counts = {"upload": 0, "get": 0, "gen": 0, "delete": 0}
    deleted: list[str] = []

    def _flaky_upload(file: str):
        counts["upload"] += 1
        if counts["upload"] == 1:
            raise OSError(8, "[Errno 8] nodename nor servname provided, or not known")
        return SimpleNamespace(name="files/retry777", state=SimpleNamespace(name="PROCESSING"))

    def _flaky_get(name: str):
        counts["get"] += 1
        if counts["get"] == 1:
            raise OSError(8, "[Errno 8] nodename nor servname provided, or not known")
        return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

    def _flaky_gen(**kwargs):
        counts["gen"] += 1
        if counts["gen"] < 3:
            raise OSError(8, "[Errno 8] nodename nor servname provided, or not known")
        return SimpleNamespace(
            text=QAReport(defects=[], summary="Clean after transient DNS recovery.").model_dump_json()
        )

    def _flaky_del(name: str):
        counts["delete"] += 1
        if counts["delete"] == 1:
            raise OSError(8, "[Errno 8] nodename nor servname provided, or not known")
        deleted.append(name)

    flaky_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [SimpleNamespace(name="models/gemini-4-carbon")],
            generate_content=_flaky_gen,
        ),
        files=SimpleNamespace(upload=_flaky_upload, get=_flaky_get, delete=_flaky_del),
    )
    rep = run_multimodal_video_qa(
        proxy_mp4,
        client=flaky_client,
        poll_interval_s=0.001,
        retry_attempts=3,
        retry_base_delay_s=0.001,
    )
    assert rep.passed is True
    assert counts == {"upload": 2, "get": 2, "gen": 3, "delete": 2}
    assert deleted == ["files/retry777"]


def test_rotation_inheritance_on_source_switch_and_cross_clip_outro_deduplication(tmp_path: Path):
    """Regression test (#42): inherit `rotation_deg` when `cover_cut_video`/`deduplicate_cut` switches source, and switch `bookend_outro` to an unused scenic clip."""
    from agvs_core.qa_critic import infer_clip_rotation_deg

    proj_dir, spec_path, manifest_path = _make_synthetic_project(tmp_path)

    # Seed manifest with:
    #  - a simultaneous Rover clip on the SAME corridor as DJI_DUP_0017 (22:20:02Z, < 180s gap -> must NOT be preferred!)
    #  - a clean unused ride-day DJI scenic clip 22 minutes away (DJI_20261214_UNUSED_0012.MP4, 21:58:00Z -> must be picked with rot=180.0!)
    #  - a second clean unused Rover scenic clip (VIDEO_UNUSED_SCENIC.MP4, 22:40:00Z -> rot=0.0!)
    #  - a Dec 12 flashback DJI clip at rot=0.0 to ensure ride-day date prefix isolation!
    man = json.loads(manifest_path.read_text(encoding="utf-8"))
    man["media_inventory"] = [
        {
            "filename": "DJI_20261212_FLASH.MP4",
            "media_type": "video",
            "duration_s": 90.0,
            "creation_time_utc": "2026-12-12T22:26:00Z",
            "editorial": {"in_gpx_ride_window": False, "speed_mph": 17.0},
        },
        {
            "filename": "DJI_20261214_SPRINT.MP4",
            "media_type": "video",
            "duration_s": 160.0,
            "creation_time_utc": "2026-12-14T21:44:00Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 8.5, "speed_mph": 29.2},
        },
        {
            "filename": "VIDEO_SWAP.MP4",
            "media_type": "video",
            "duration_s": 80.0,
            "creation_time_utc": "2026-12-14T21:44:05Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 8.5, "speed_mph": 28.5},
        },
        {
            "filename": "DJI_DUP_0017.MP4",
            "media_type": "video",
            "duration_s": 147.0,
            "creation_time_utc": "2026-12-14T22:20:00Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 22.0, "speed_mph": 16.0},
        },
        {
            "filename": "VIDEO_SIMUL_CORRIDOR.MP4",
            "media_type": "video",
            "duration_s": 55.0,
            "creation_time_utc": "2026-12-14T22:20:02Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 22.0, "speed_mph": 16.0},
        },
        {
            "filename": "DJI_20261214_UNUSED_0012.MP4",
            "media_type": "video",
            "duration_s": 80.5,
            "creation_time_utc": "2026-12-14T21:58:00Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 14.1, "speed_mph": 23.4},
            "continuous_roll_anchors": [{"kind": "max_speed_peak", "src_in_s": 5.2, "dur_s": 5.5}],
        },
        {
            "filename": "VIDEO_UNUSED_SCENIC.MP4",
            "media_type": "video",
            "duration_s": 60.0,
            "creation_time_utc": "2026-12-14T22:40:00Z",
            "editorial": {"in_gpx_ride_window": True, "distance_km": 29.0, "speed_mph": 18.5},
            "continuous_roll_anchors": [{"kind": "max_speed_peak", "src_in_s": 10.5, "dur_s": 5.5}],
        },
    ]
    manifest_path.write_text(json.dumps(man, indent=2), encoding="utf-8")

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    # Rename DJI_SPRINT -> DJI_20261214_SPRINT.MP4 (rot=180.0) and add a flashback DJI_20261212_FLASH.MP4 (rot=0.0)
    # plus an upright Rover Cut 4 (`VIDEO_SPRINT_POV.MP4`, rot=0.0) that will be covered by `DJI_20261214_SPRINT.MP4`!
    spec["cuts"] = [
        {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5, "a1_gain": -60.0},
        {"cut_num": 2, "source": "DJI_20261212_FLASH.MP4", "is_still": False, "src_in": 10.0, "dur": 4.0, "rotation_deg": 0.0, "a1_gain": -28.0},
        {"cut_num": 3, "source": "DJI_20261214_SPRINT.MP4", "is_still": False, "src_in": 44.3, "dur": 8.0, "rotation_deg": 180.0, "a1_gain": -28.0},
        {"cut_num": 4, "source": "VIDEO_SWAP.MP4", "is_still": False, "src_in": 20.0, "dur": 5.2, "a1_gain": -26.0},
        {"cut_num": 5, "source": "DJI_DUP_0017.MP4", "is_still": False, "src_in": 124.0, "dur": 4.3, "rotation_deg": 180.0, "a1_gain": -28.0},
        {"cut_num": 6, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5, "a1_gain": -60.0},
    ]
    spec["boosted_dialogs"] = []
    spec["dual_cam_composites"] = []
    spec["bookends"]["first_clip"] = "DJI_20261214_SPRINT.MP4"
    spec["bookends"]["intro_clip_rotation_deg"] = 180.0
    spec["bookends"]["last_clip"] = "DJI_DUP_0017.MP4"
    spec["bookends"]["outro_clip_start_s"] = 124.0
    spec["bookends"]["outro_clip_rotation_deg"] = 180.0
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (proj_dir / "overlays" / ".bookends_hash").write_text("oldhash", encoding="utf-8")

    # Unit-check `infer_clip_rotation_deg` across exact sibling cuts, ride-day DJI, flashback DJI, and Rover VIDEO_*
    assert infer_clip_rotation_deg("DJI_20261214_SPRINT.MP4", spec) == 180.0
    assert infer_clip_rotation_deg("DJI_20261214_UNUSED_0012.MP4", spec) == 180.0
    assert infer_clip_rotation_deg("DJI_20261212_OTHER.MP4", spec) == 0.0
    assert infer_clip_rotation_deg("VIDEO_UNUSED_SCENIC.MP4", spec, fallback_rot=180.0) == 0.0

    defects = [
        # 1. Cut 4 (upright VIDEO_SWAP.MP4, rot=0.0) covered by inverted DJI_20261214_SPRINT.MP4 -> MUST inherit rot=180.0!
        QADefect(
            severity="P1",
            start_s=15.5,
            end_s=20.7,
            defect_type="downward_pavement_flash",
            description="Downward pavement jerk in Cut 4",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(
                action="cover_cut_video",
                cut_num=4,
                new_source="DJI_20261214_SPRINT.MP4",
                new_src_in=52.3,
            ),
        ),
        # 2. Cut 6 (`bookend_outro`) duplicates Cut 5 (`DJI_DUP_0017.MP4`) -> MUST switch `last_clip` to unused clip >= 180s away!
        QADefect(
            severity="P1",
            start_s=25.0,
            end_s=30.5,
            defect_type="duplicate_source_subclip",
            description="Duplicate source subclip DJI_DUP_0017.MP4 reused at bookend_outro Cut 6",
            source="deterministic",
            recommended_spec_patch=QASpecPatch(action="deduplicate_cut", cut_num=6),
        ),
    ]

    res = apply_qa_patches_to_timeline_spec(spec_path, defects, manifest_path=manifest_path)
    assert res["spec_mutated"] is True
    healed = json.loads(spec_path.read_text(encoding="utf-8"))

    # Cut 4 inherited rotation_deg == 180.0 immediately in Pass 1!
    c4 = next(c for c in healed["cuts"] if c["cut_num"] == 4)
    assert c4["source"] == "DJI_20261214_SPRINT.MP4"
    assert c4["src_in"] == 52.3
    assert c4["rotation_deg"] == 180.0

    # bookend_outro switched to completely unused DJI_20261214_UNUSED_0012.MP4 (NOT DJI_DUP_0017 and NOT simultaneous VIDEO_SIMUL_CORRIDOR!)
    assert healed["bookends"]["last_clip"] == "DJI_20261214_UNUSED_0012.MP4"
    assert healed["bookends"]["outro_clip_start_s"] == 5.2
    assert healed["bookends"]["outro_clip_rotation_deg"] == 180.0
    assert not (proj_dir / "overlays" / ".bookends_hash").exists()

    # Also verify switching a 180° DJI cut to a Rover VIDEO_* clip resets rotation_deg to 0.0!
    apply_qa_patches_to_timeline_spec(
        spec_path,
        [
            QADefect(
                severity="P1",
                start_s=20.7,
                end_s=25.0,
                defect_type="duplicate_broll_clip",
                description="Cut 5 straightaway B-roll duplicate",
                source="multimodal",
                recommended_spec_patch=QASpecPatch(
                    action="deduplicate_cut",
                    cut_num=5,
                    new_source="VIDEO_UNUSED_SCENIC.MP4",
                    new_src_in=10.5,
                ),
            )
        ],
        manifest_path=manifest_path,
    )
    healed2 = json.loads(spec_path.read_text(encoding="utf-8"))
    c5 = next(c for c in healed2["cuts"] if c["cut_num"] == 5)
    assert c5["source"] == "VIDEO_UNUSED_SCENIC.MP4"
    assert c5["rotation_deg"] == 0.0


def test_intentional_closing_dip_to_black_never_misflagged_as_trailing_black(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression test (#46): suppress false-positive multimodal `trailing_black*` on verified-clean `<= 0.8s` closing `dip_to_black`, while keeping real EOF defects."""
    import agvs_core.qa_critic as qc

    proj_dir = tmp_path / "2026-12-14_ClosingDip_Verify"
    (proj_dir / "overlays").mkdir(parents=True, exist_ok=True)
    proxy_mp4 = tmp_path / "closing_dip_qa_proxy.mp4"
    proxy_mp4.write_bytes(b"fake_proxy")

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "bgm_tracks": [{"file": "demo.mp3", "start_s": 0.0, "end_s": 375.51}],
        "cuts": [
            {"cut_num": 1, "source": "VIDEO_MAIN.MP4", "is_still": False, "src_in": 0.0, "dur": 370.01, "a1_gain": -12.0},
            {"cut_num": 2, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.50, "a1_gain": -60.0},
        ],
    }
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")

    # Seed `.fcproj` with a constitutional 0.55s closing dip_to_black -> readable hold = 5.50 - 0.55 = 4.95s (>= 4.5s)
    fcproj_doc = {
        "project": {
            "items": {
                "seq1": {
                    "kind": {
                        "Sequence": {
                            "video_tracks": [
                                {
                                    "items": [],
                                    "transitions": [
                                        {
                                            "to": None,
                                            "duration": int(0.55 * qc.TICKS_PER_SEC),
                                            "effect": {"effect": "dip_to_black"},
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                }
            }
        }
    }
    (proj_dir / f"{proj_dir.name}.fcproj").write_text(json.dumps(fcproj_doc), encoding="utf-8")

    # 1. Prompt explicitly forbids flagging constitutional <= 0.8s closing dip_to_black
    cuts_win = qc._compute_cut_timeline_windows(spec, overlays_dir=proj_dir / "overlays", raw_dir=proj_dir)
    prompt_txt = qc._build_cold_eyes_critic_prompt(proj_dir.name, "en", cuts_win, spec)
    assert "CONSTITUTIONAL CLOSING `dip_to_black` RULE (DO NOT FLAG!)" in prompt_txt
    assert "<= 0.8s" in prompt_txt

    # 2. Clean deterministic EOF (`375.50 == 375.50`, `blackdetect=None`, `4.95s >= 4.5s` hold):
    #    False-positive `[P1] 374.90s..375.51s trailing_black_frames_at_eof` MUST be filtered out -> `passed=True`!
    monkeypatch.setattr(qc, "_probe_stream_durations", lambda _p: (375.50, 375.50))
    monkeypatch.setattr(qc, "_detect_trailing_black_eof", lambda _p, _v: None)

    fp_defect = QADefect(
        severity="P1",
        start_s=374.90,
        end_s=375.51,
        defect_type="trailing_black_frames_at_eof",
        description="The closing Polaroid credit card disappears into ~0.6s of trailing black frames at EOF.",
        source="multimodal",
        recommended_spec_patch=QASpecPatch(action="clamp_audio_to_v1"),
    )
    mock_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: [SimpleNamespace(name="models/gemini-4-carbon")],
            generate_content=lambda **kw: SimpleNamespace(
                text=QAReport(defects=[fp_defect], summary="Flagged closing fade.").model_dump_json()
            ),
        ),
        files=SimpleNamespace(
            upload=lambda file: SimpleNamespace(name="files/dip1", state=SimpleNamespace(name="ACTIVE")),
            get=lambda name: SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE")),
            delete=lambda name: None,
        ),
    )
    rep_clean = run_multimodal_video_qa(proxy_mp4, project_dir=proj_dir, spec=spec, client=mock_client, poll_interval_s=0.001)
    assert rep_clean.defects == []
    assert rep_clean.p1_count == 0
    assert rep_clean.passed is True

    # `_deduplicate_defects` also filters it when deterministic EOF is clean, and preserves it when NOT clean!
    assert qc._deduplicate_defects([], [fp_defect], outro_end_s=375.51, eof_deterministic_clean=True) == []
    assert len(qc._deduplicate_defects([], [fp_defect], outro_end_s=375.51, eof_deterministic_clean=False)) == 1

    # 3. Genuine > 0.95s black tail (`374.10..375.51s`) or frozen-Polaroid defect or audio > video MUST NEVER be filtered!
    long_black = QADefect(
        severity="P1",
        start_s=374.10,
        end_s=375.51,
        defect_type="trailing_black_frames_at_eof",
        description="1.41s un-faded black tail at EOF",
        source="multimodal",
    )
    frozen_outro = QADefect(
        severity="P1",
        start_s=374.85,
        end_s=375.51,
        defect_type="frozen_outro_polaroid_and_trailing_black",
        description="Frozen static frame and dark macroblock tail",
        source="multimodal",
    )
    assert len(qc._deduplicate_defects([], [long_black], outro_end_s=375.51, eof_deterministic_clean=True)) == 1
    assert len(qc._deduplicate_defects([], [frozen_outro], outro_end_s=375.51, eof_deterministic_clean=True)) == 1

    # And if audio stream exceeds video stream (`376.50 > 375.50`), `_verify_clean_closing_outro_eof` returns False!
    monkeypatch.setattr(qc, "_probe_stream_durations", lambda _p: (375.50, 376.50))
    eof_ok, _ = qc._verify_clean_closing_outro_eof(proxy_mp4, proj_dir, cuts_win, spec)
    assert eof_ok is False


def test_ban_decimal_speeds_and_redundant_watt_dumps_in_bookends_and_v2_badges(tmp_path: Path):
    """Regression test (#57): flag `P2` `redundant_telemetry_in_card_or_bookend` and auto-sanitize fractional speeds & watt dumps while preserving V3 speech cards."""
    proj_dir = tmp_path / "2026-12-14_TelemetrySanitize_Test"
    overlays_dir = proj_dir / "overlays"
    overlays_dir.mkdir(parents=True, exist_ok=True)
    (overlays_dir / ".bookends_hash").write_text("stale_bk_hash", encoding="utf-8")
    (overlays_dir / "badge_03_raven_sprint.png").write_bytes(b"stale_png")
    (overlays_dir / "badge_03_raven_sprint_ru.png").write_bytes(b"stale_png_ru")

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "bgm_tracks": [{"file": "demo.mp3", "start_s": 0.0, "end_s": 13.5}],
        "bookends": {
            "enabled": True,
            "first_clip": "DJI_A.MP4",
            "intro_clip_start_s": 0.0,
            "last_clip": "DJI_B.MP4",
            "outro_clip_start_s": 5.0,
            "distance_mi": 20.1,
            "elevation_ft": 630,
            "turnaround_label": "RAVEN SPRINT & CV LINK LOOP (29.2 MPH)",
            "turnaround_label_ru": "ГОНКА С ВОРОНАМИ НА CV LINK (47 КМ/Ч)",
            "short_title": "RACING RAVENS AT 29.2 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K",
            "short_title_ru": "НАПЕРЕГОНКИ С ВОРОНАМИ (47 КМ/Ч) — ВЕЛО-ПРОЕЗДКА-БОЛТАЛКА 4K",
            "studio_motto": "Turning a Camera Test Into a 29.2 MPH Race Against Desert Ravens",
            "cast_credits": [
                "Alexander Komlik — Rider & Narrator",
                "The Whitewater Levee Raven Colony — 6 Pacesetters Banking at 29.2 MPH",
            ],
            "cast_credits_ru": [
                "Александр Комлик — Велогонщик",
                "Стая воронов на дамбе Уайтуотер — 6 крылатых соперников на скорости 47 км/ч",
            ],
            "steed_credit": "2021 Trek Émonda SLR 9 Di2 (Shimano FC-R9100-P · 743 W Peak Power)",
            "steed_credit_ru": "2021 Trek Émonda SLR 9 Di2 (мощемер FC-R9100-P · пик 743 Вт)",
            "tech_credits": ["DJI Osmo Action 5 Pro & BleeqUP Rover · Garmin Edge 1040"],
        },
        "cuts": [
            {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5, "a1_gain": -60.0},
            {"cut_num": 2, "source": "VIDEO_MAIN.MP4", "is_still": False, "src_in": 0.0, "dur": 4.5, "a1_gain": -16.0},
            {"cut_num": 3, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5, "a1_gain": -60.0},
        ],
        "overlays": [
            {
                "kind": "character_badge",
                "file": "badge_03_raven_sprint.png",
                "start_s": 4.0,
                "dur_s": 3.5,
                "title": "CV LINK RAVEN RACE · 29.2 MPH",
                "subtitle": "6 Ravens & Wing Shadows Ahead · 262 W Avg / 450 W Surge",
                "title_ru": "ГОНКА С ВОРОНАМИ · 47,0 КМ/Ч",
                "subtitle_ru": "6 воронов над передним колесом · 262 Вт ср. / 450 Вт рывок",
            },
            {
                "kind": "translation_subtitle",
                "file": "sub_cut02_en.png",
                "start_s": 4.0,
                "dur_s": 4.0,
                "spoken_lang": "en",
                "track": "V3",
                "max_chars_per_page": 48,
                "spoken": "Flying at 28.5 mph and 450 W!",
            },
        ],
    }
    spec_path = proj_dir / "timeline_spec.json"
    spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")

    det = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    telem_defs = [d for d in det if d.defect_type == "redundant_telemetry_in_card_or_bookend"]
    assert len(telem_defs) == 1
    assert telem_defs[0].severity == "P2"
    assert telem_defs[0].recommended_spec_patch is not None
    assert telem_defs[0].recommended_spec_patch.action == "sanitize_card_and_bookend_telemetry"

    res = apply_qa_patches_to_timeline_spec(spec_path, det)
    assert res["spec_mutated"] is True
    assert any("sanitize_card_and_bookend_telemetry" in a for a in res["actions"])

    healed = json.loads(spec_path.read_text(encoding="utf-8"))
    bk = healed["bookends"]
    assert bk["distance_mi"] == 20.1
    assert bk["elevation_ft"] == 630
    assert bk["turnaround_label"] == "RAVEN SPRINT & CV LINK LOOP"
    assert bk["turnaround_label_ru"] == "ГОНКА С ВОРОНАМИ НА CV LINK"
    assert bk["short_title"] == "RACING RAVENS AT 30 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K"
    assert bk["short_title_ru"] == "НАПЕРЕГОНКИ С ВОРОНАМИ — ВЕЛО-ПРОЕЗДКА-БОЛТАЛКА 4K"
    assert bk["studio_motto"] == "Turning a Camera Test Into a 30 MPH Race Against Desert Ravens"
    assert bk["cast_credits"][1] == "The Whitewater Levee Raven Colony — 6 Pacesetters"
    assert bk["cast_credits_ru"][1] == "Стая воронов на дамбе Уайтуотер — 6 крылатых соперников"
    assert bk["steed_credit"] == "2021 Trek Émonda SLR 9 Di2 (Shimano FC-R9100-P)"
    assert bk["steed_credit_ru"] == "2021 Trek Émonda SLR 9 Di2 (мощемер FC-R9100-P)"

    b3 = healed["overlays"][0]
    assert b3["title"] == "CV LINK RAVEN RACE"
    assert b3["subtitle"] == "6 Ravens & Wing Shadows Ahead"
    assert b3["title_ru"] == "ГОНКА С ВОРОНАМИ"
    assert b3["subtitle_ru"] == "6 воронов над передним колесом"

    # V3 spoken speech card MUST remain completely untouched!
    assert healed["overlays"][1]["spoken"] == "Flying at 28.5 mph and 450 W!"

    # Cached bookends hash & stale V2 badge PNGs invalidated
    assert not (overlays_dir / ".bookends_hash").exists()
    assert not (overlays_dir / "badge_03_raven_sprint.png").exists()
    assert not (overlays_dir / "badge_03_raven_sprint_ru.png").exists()

    # Re-audit confirms 0 remaining redundant_telemetry_in_card_or_bookend defects
    det_after = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    assert [d for d in det_after if d.defect_type == "redundant_telemetry_in_card_or_bookend"] == []


def test_demote_a1_dialog_effort_mismatch_and_orphan_utterance_transmutation(tmp_path: Path):
    from agvs_core.qa_critic import _build_cold_eyes_critic_prompt

    proj_dir = tmp_path / "2026-12-15_Effort_And_Thought_Arc_Test"
    overlays_dir = proj_dir / "overlays"
    overlays_dir.mkdir(parents=True)

    (proj_dir / "dialog_cut02.wav").write_bytes(b"RIFF_STALE")
    (proj_dir / "dialog_cut03.wav").write_bytes(b"RIFF_STALE")
    (proj_dir / "dialog_cut04.wav").write_bytes(b"RIFF_KEEP")
    (overlays_dir / "sub_cut02.png").write_bytes(b"PNG_STALE")

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "cuts": [
            {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5, "a1_gain": -60.0},
            {"cut_num": 2, "source": "DJI_CRUISE.MP4", "is_still": False, "src_in": 10.0, "dur": 8.0, "a1_gain": 0.0},
            {"cut_num": 3, "source": "VIDEO_ORPHAN.MP4", "is_still": False, "src_in": 40.0, "dur": 4.5, "a1_gain": 0.0},
            {"cut_num": 4, "source": "VIDEO_NINA_CHAT.MP4", "is_still": False, "src_in": 5.0, "dur": 5.0, "a1_gain": 0.0},
            {"cut_num": 5, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5, "a1_gain": -60.0},
        ],
        "boosted_dialogs": [
            {"cut_num": 2, "stem_file": "dialog_cut02.wav", "gain_db": 0.0},
            {"cut_num": 3, "stem_file": "dialog_cut03.wav", "gain_db": 0.0},
            {"cut_num": 4, "stem_file": "dialog_cut04.wav", "gain_db": 0.0},
        ],
        "vo_cues": [],
        "live_subtitles": [
            {"start_s": 3.8, "end_s": 11.2, "text": {"en": "Panting wind-clipped UI ramble..."}},
            {"start_s": 16.2, "end_s": 20.8, "text": {"en": "Hey Nina, look at the mountains!"}},
        ],
        "overlays": [
            {
                "kind": "translation_subtitle",
                "file": "sub_cut02.png",
                "start_s": 3.8,
                "dur_s": 7.2,
                "spoken_lang": "ru",
                "track": "V3",
                "spoken": "Забыл шумодав...",
                "english": "Forgot noise cancellation...",
            }
        ],
    }
    spec_path = proj_dir / "timeline_spec.json"
    spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")

    prompt_txt = _build_cold_eyes_critic_prompt(proj_dir.name, "en", [], spec, project_dir=proj_dir)
    assert "CHECK ALL 12 CATEGORIES" in prompt_txt
    assert "nonsensical_or_meta_card_copy" in prompt_txt
    assert "visual_factual_contradiction" in prompt_txt
    assert "strained_or_windy_a1_effort_mismatch" in prompt_txt
    assert "orphan_out_of_context_utterance" in prompt_txt
    assert "demote_a1_dialog" in prompt_txt

    defects = [
        QADefect(
            severity="P1",
            start_s=3.5,
            end_s=11.5,
            defect_type="strained_or_windy_a1_effort_mismatch",
            description="Un-cancelled wind noise and labored Zone 3 breathing over calm cruising camera UI commentary.",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(
                action="demote_a1_dialog",
                cut_num=2,
                replacement_vo_text=(
                    "Switching to HorizonBalancing locked out Ultra-Wide—moving the mount took 28 seconds "
                    "before rolling back up to 29.2 mph, a tradeoff I will gladly take."
                ),
            ),
        ),
        QADefect(
            severity="P1",
            start_s=11.5,
            end_s=16.0,
            defect_type="orphan_out_of_context_utterance",
            description="Isolated mid-thought A1 fragment with no setup or payoff ('Why is he saying this?').",
            source="multimodal",
        ),
    ]

    res = apply_qa_patches_to_timeline_spec(spec_path, defects)
    assert res["spec_mutated"] is True
    assert sum("demote_a1_dialog" in a for a in res["actions"]) == 2

    healed = json.loads(spec_path.read_text(encoding="utf-8"))
    # Only Cut 4 (2-person Nina banter) remains in boosted_dialogs
    assert [b["cut_num"] for b in healed["boosted_dialogs"]] == [4]
    assert not (proj_dir / "dialog_cut02.wav").exists()
    assert not (proj_dir / "dialog_cut03.wav").exists()
    assert (proj_dir / "dialog_cut04.wav").exists()

    # Wind-damaged Cut 2 muted (-60.0 dB), orphan clean-air Cut 3 bedded (-28.0 dB)
    cuts_by_num = {c["cut_num"]: c for c in healed["cuts"]}
    assert cuts_by_num[2]["a1_gain"] == -60.0
    assert cuts_by_num[3]["a1_gain"] == -28.0

    # Orphan live_subtitles & V3 card on Cut 2 purged, Cut 4 subtitle preserved
    assert len(healed["live_subtitles"]) == 1
    assert "Nina" in healed["live_subtitles"][0]["text"]["en"]
    assert healed["overlays"] == []
    assert not (overlays_dir / "sub_cut02.png").exists()

    # Transmuted 4-beat VO cue added & decimal speed rounded to 5-unit milestone (30 mph)
    assert len(healed["vo_cues"]) == 1
    assert healed["vo_cues"][0]["id"] == "qa_vo_cut02"
    ns_doc = json.loads((proj_dir / "narration_scripts.json").read_text(encoding="utf-8"))
    assert "30 mph" in ns_doc["en"]["qa_vo_cut02"]
    assert "29.2" not in ns_doc["en"]["qa_vo_cut02"]


def test_card_semantic_sanity_blocks_ultra_wide_descent_and_heals_cleanly(tmp_path: Path):
    from agvs_core.qa_critic import sanitize_card_semantic_copy

    # 1. Category-error camera modifiers on geography ("ULTRA-WIDE DESCENT") & rig jargon ("Natural Road-Bike Lean")
    assert sanitize_card_semantic_copy("ANDREAS CANYON · ULTRA-WIDE DESCENT") == "ANDREAS CANYON · DESCENT"
    assert (
        sanitize_card_semantic_copy("Seven Sweeping Canyon Curves · Natural Road-Bike Lean")
        == "Seven Sweeping Canyon Curves"
    )
    assert sanitize_card_semantic_copy("АНДРЕАС-КАНЬОН · УЛЬТРАШИРОКИЙ СПУСК") == "АНДРЕАС-КАНЬОН · СПУСК"
    assert (
        sanitize_card_semantic_copy("Five-Minute Granite Switchback Ascent · Pure Canyon Music")
        == "Five-Minute Granite Switchback Ascent"
    )

    # 2. On `release_tier == "lab_exercise"`, explicit camera-mode cards ("ACTION 5 PRO · ULTRA-WIDE FOV") ARE allowed,
    #    while category-error geography ("ULTRA-WIDE DESCENT") is STILL stripped!
    assert (
        sanitize_card_semantic_copy("ACTION 5 PRO · ULTRA-WIDE FOV", is_lab_exercise=True)
        == "ACTION 5 PRO · ULTRA-WIDE FOV"
    )
    assert sanitize_card_semantic_copy("ULTRA-WIDE DESCENT", is_lab_exercise=True) == "DESCENT"

    # 3. End-to-end deterministic audit (`P1` `nonsensical_or_meta_card_copy`) + `sanitize_card_semantics` self-heal
    proj_dir = tmp_path / "2026-12-10_Semantic_Card_Audit"
    overlays_dir = proj_dir / "overlays"
    overlays_dir.mkdir(parents=True)
    stale_png = overlays_dir / "badge_andreas_fast_descent.png"
    stale_png.write_bytes(b"OLD_PNG")

    spec_path = proj_dir / "timeline_spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "project_name": proj_dir.name,
                "release_tier": "main_feature",
                "cuts": [{"cut_num": 1, "source": "DJI_001.MP4", "src_in": 2.0, "dur": 12.0}],
                "overlays": [
                    {
                        "kind": "character_badge",
                        "file": "badge_andreas_fast_descent.png",
                        "start_s": 2.0,
                        "dur_s": 5.0,
                        "title": "ANDREAS CANYON · ULTRA-WIDE DESCENT",
                        "subtitle": "Seven Sweeping Canyon Curves · Natural Road-Bike Lean",
                        "title_ru": "АНДРЕАС-КАНЬОН · УЛЬТРАШИРОКИЙ СПУСК",
                        "subtitle_ru": "Семь стремительных виражей каньона · Живой наклон шоссейника",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    defects = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    sem_defects = [d for d in defects if d.defect_type == "nonsensical_or_meta_card_copy"]
    assert len(sem_defects) == 1
    assert sem_defects[0].severity == "P1"

    heal_res = apply_qa_patches_to_timeline_spec(spec_path, sem_defects)
    assert heal_res["spec_mutated"] is True
    assert not stale_png.exists()

    healed = json.loads(spec_path.read_text(encoding="utf-8"))
    ov0 = healed["overlays"][0]
    assert ov0["title"] == "ANDREAS CANYON · DESCENT"
    assert ov0["subtitle"] == "Seven Sweeping Canyon Curves"
    assert ov0["title_ru"] == "АНДРЕАС-КАНЬОН · СПУСК"
    assert ov0["subtitle_ru"] == "Семь стремительных виражей каньона"

    post_defects = [
        d for d in run_deterministic_qa_audit(proj_dir, run_media_probes=False) if d.defect_type == "nonsensical_or_meta_card_copy"
    ]
    assert post_defects == []


def test_visual_factual_contradiction_rewrites_vo_cue_and_invalidates_cached_tts(tmp_path: Path):
    from agvs_core.qa_critic import _build_cold_eyes_critic_prompt

    proj_dir = tmp_path / "2026-12-14_Sunrise_Way_Fact_Check"
    proj_dir.mkdir(parents=True)

    ns_path = proj_dir / "narration_scripts.json"
    ns_path.write_text(
        json.dumps(
            {
                "en": {
                    "cue_sunrise_bridge": (
                        "Under this bridge, the painted bike path bends into a sharp ninety-degree turn "
                        "— even though the entire apron is wide-open asphalt you could slice straight across diagonally."
                    )
                },
                "ru": {
                    "cue_sunrise_bridge": (
                        "Под этим мостом разметка делает резкий поворот на девяносто градусов — "
                        "хотя вся площадка вокруг покрыта широким открытым асфальтом."
                    )
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    stale_vo_en = proj_dir / "voiceover_en_cue_sunrise_bridge_paced.wav"
    stale_vo_ru = proj_dir / "voiceover_ru_cue_sunrise_bridge_paced.wav"
    stale_mix_en = proj_dir / "full_audio_en.m4a"
    for p in (stale_vo_en, stale_vo_ru, stale_mix_en):
        p.write_bytes(b"STALE_AUDIO")

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "cuts": [{"cut_num": 1, "source": "VIDEO_SUNRISE.MP4", "src_in": 10.0, "dur": 14.0}],
        "vo_cues": [{"id": "cue_sunrise_bridge", "start_s": 1.0, "max_dur_s": 12.2}],
        "live_subtitles": [{"start_s": 1.0, "end_s": 13.0, "text": {"en": "wide-open asphalt under Sunrise Way"}}],
    }
    spec_path = proj_dir / "timeline_spec.json"
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")

    # 1. Verify prompt exposes full VO script text & live A1 subtitles to Gemini 4 Carbon for pixel-level fact-checking
    prompt_txt = _build_cold_eyes_critic_prompt(proj_dir.name, "en", [], spec, project_dir=proj_dir)
    assert "wide-open asphalt you could slice straight across diagonally" in prompt_txt
    assert "LIVE A1 SUBTITLES:" in prompt_txt
    assert "visual_factual_contradiction" in prompt_txt

    # 2. Verify `rewrite_vo_cue` updates EN + RU narration scripts and purges stale TTS WAVs & full_audio mix
    defects = [
        QADefect(
            severity="P1",
            start_s=1.0,
            end_s=13.0,
            defect_type="visual_factual_contradiction",
            description="VO claims 'wide-open asphalt' under Sunrise Way bridge, but the frame clearly shows poured light-grey concrete slabs.",
            source="multimodal",
            recommended_spec_patch=QASpecPatch(
                action="rewrite_vo_cue",
                cue_id="cue_sunrise_bridge",
                replacement_vo_text=(
                    "Under this bridge, the painted bike path bends into a sharp ninety-degree turn "
                    "— even though the entire apron is wide-open concrete you could slice straight across diagonally."
                ),
                replacement_vo_text_ru=(
                    "Под этим мостом разметка делает резкий поворот на девяносто градусов — "
                    "хотя вся площадка вокруг залита широким открытым бетоном."
                ),
            ),
        )
    ]

    heal_res = apply_qa_patches_to_timeline_spec(spec_path, defects)
    assert heal_res["spec_mutated"] is True
    assert any("rewrite_vo_cue" in a for a in heal_res["actions"])

    updated_ns = json.loads(ns_path.read_text(encoding="utf-8"))
    assert "wide-open concrete" in updated_ns["en"]["cue_sunrise_bridge"]
    assert "asphalt" not in updated_ns["en"]["cue_sunrise_bridge"]
    assert "бетоном" in updated_ns["ru"]["cue_sunrise_bridge"]
    assert not stale_vo_en.exists()
    assert not stale_vo_ru.exists()
    assert not stale_mix_en.exists()


def test_p0_thumbnail_authenticity_exact_kit_heic_resolution_and_preupload_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Regression test for Dec 10 Indian Canyons Director's Cut thumbnail bug:
      1. `resolve_project_thumbnail_asset` resolves `IMG_9797.jpg` in Storyboard.md to `IMG_9797.HEIC`
         in the linked `raw_media_folder` and blocks archival flashbacks (`P1140853.jpg`) from being used
         as the present-day rider hero (`allow_archival=False`).
      2. `generate_project_youtube_metadata(..., thumb_mode='composite_ai')` refuses to run with a missing
         configured `hero_image` (`ThumbnailQAViolationError`) instead of passing `hero_img_path=None`
         and letting Gemini Image hallucinate a fake cyclist.
      3. `audit_thumbnail_authenticity` + `assert_thumbnail_passes_qa` block (`P0` `ThumbnailQAViolationError`)
         synthetic/wrong-kit cyclists, headless Polaroid crops, and unreferenced foreground cyclists,
         and block `upload_raw_video` / `set_live_youtube_thumbnail` before any bytes reach YouTube,
         while caching verified SHA-256 hashes in `youtube_metadata.json['thumbnail_qa_hashes']`.
    """
    from unittest.mock import MagicMock
    from PIL import Image
    import agvs_core.config as cfg_mod
    from agvs_core.qa_critic import (
        ThumbnailQAVerdict,
        ThumbnailQAViolationError,
        assert_thumbnail_passes_qa,
        audit_thumbnail_authenticity,
        resolve_project_thumbnail_asset,
    )
    from agvs_core.youtube_pub import generate_project_youtube_metadata, set_live_youtube_thumbnail

    hot_root = tmp_path / "Movies"
    raw_dir = hot_root / "2026" / "2026-12-10_Indian_Canyon_CV_Link"
    raw_dir.mkdir(parents=True)
    monkeypatch.setattr(cfg_mod, "get_hot_media_dir", lambda: hot_root)
    import agvs_core.qa_critic as qc_mod
    monkeypatch.setattr(qc_mod, "get_hot_media_dir", lambda: hot_root)

    proj_dir = tmp_path / "Catalog" / "2026" / "2026-12-10_Indian_Canyon_Directors_Cut"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project_manifest.json").write_text(
        json.dumps({"raw_media_folder": "2026/2026-12-10_Indian_Canyon_CV_Link"}),
        encoding="utf-8",
    )

    # Create real 16:9 test images (including `.HEIC` extension fallback + `P1140856.jpg` archival inset)
    hero_heic = raw_dir / "IMG_9797.HEIC"
    Image.new("RGB", (1600, 1200), (30, 80, 190)).save(hero_heic, format="JPEG")
    archival_inset = raw_dir / "P1140856.jpg"
    Image.new("RGB", (1600, 1200), (140, 130, 110)).save(archival_inset, format="JPEG")

    # 1. `IMG_9797.jpg` in Storyboard automatically resolves to `IMG_9797.HEIC`, while archival `P1140856.jpg`
    # is rejected as a present-day hero (`allow_archival=False`) and accepted as an inset (`allow_archival=True`).
    assert resolve_project_thumbnail_asset(proj_dir, "IMG_9797.jpg", allow_archival=False) == hero_heic
    assert resolve_project_thumbnail_asset(proj_dir, "P1140856.jpg", allow_archival=False) is None
    assert resolve_project_thumbnail_asset(proj_dir, "P1140856.jpg", allow_archival=True) == archival_inset

    # 2. Missing configured `hero_image` in Storyboard.md hard-fails before calling Gemini Image
    (proj_dir / "Storyboard.md").write_text(
        "# Storyboard\n"
        "* **Primary:** `Indian Canyons Director's Cut | Palm Springs`\n\n"
        "## Section 5\n"
        "```yaml\n"
        "thumbnail:\n"
        "  style: composite_ai\n"
        "  hero_image: \"NONEXISTENT_SELFIE.jpg\"\n"
        "  headline_text: \"INDIAN CANYONS\"\n"
        "```\n",
        encoding="utf-8",
    )
    fake_mp4 = tmp_path / "export.mp4"
    fake_mp4.write_bytes(b"\x00" * 256)
    with pytest.raises(ThumbnailQAViolationError, match="Refusing to invoke composite_ai without real rider pixels"):
        generate_project_youtube_metadata(proj_dir, fake_mp4, thumb_mode="composite_ai")

    # Restore valid Storyboard hero_image and write a realistic non-uniform 1920x1080 candidate thumbnail
    (proj_dir / "Storyboard.md").write_text(
        "# Storyboard\n"
        "* **Primary:** `Indian Canyons Director's Cut | Palm Springs`\n\n"
        "## Section 5\n"
        "```yaml\n"
        "thumbnail:\n"
        "  style: composite_ai\n"
        "  hero_image: \"IMG_9797.jpg\"\n"
        "  secondary_flashback_inset: \"P1140856.jpg\"\n"
        "  headline_text: \"INDIAN CANYONS · DIRECTOR'S CUT\"\n"
        "```\n",
        encoding="utf-8",
    )
    bad_thumb = proj_dir / "thumbnail.jpg"
    im_var = Image.new("RGB", (1920, 1080), (40, 90, 160))
    for x in range(0, 960):
        for y in range(0, 540):
            im_var.putpixel((x, y), (220, 180, 50))
    im_var.save(bad_thumb, format="JPEG", quality=92)
    meta_path = proj_dir / "youtube_metadata.json"
    meta_path.write_text(json.dumps({"project_name": proj_dir.name}), encoding="utf-8")

    # 3. Mock Gemini 4 Carbon Vision returning a wrong-kit + headless-crop verdict -> blocked at P0!
    class _FakeResp:
        def __init__(self, verdict: ThumbnailQAVerdict) -> None:
            self.parsed = verdict
            self.text = verdict.model_dump_json()

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = _FakeResp(
        ThumbnailQAVerdict(
            passed=False,
            depicts_foreground_person=True,
            person_identity_matches_reference=False,
            kit_and_helmet_match_reference=False,
            bike_matches_reference=False,
            has_headless_or_severed_body_crop=True,
            headline_legible_and_accurate=True,
            defect_type="wrong_thumbnail_kit_or_bike",
            summary="Synthetic rider in black vest on black bike instead of blue/red SJBC kit & orange Trek, plus headless Polaroid crop.",
        )
    )

    defs_bad = audit_thumbnail_authenticity(bad_thumb, project_dir=proj_dir, client=mock_client)
    assert len(defs_bad) == 1
    assert defs_bad[0].severity == "P0"
    assert "rider jersey/kit or helmet does not match" in defs_bad[0].description
    assert "headless torso" in defs_bad[0].description

    mock_yt = MagicMock()
    monkeypatch.setattr(
        qc_mod,
        "audit_thumbnail_authenticity",
        lambda tp, **kw: defs_bad,
    )
    with pytest.raises(ThumbnailQAViolationError, match="P0 Thumbnail QA Gate blocked"):
        set_live_youtube_thumbnail("oQr4czJQjGs", bad_thumb, meta_path=meta_path, youtube=mock_yt)
    mock_yt.thumbnails.return_value.set.assert_not_called()

    # 4. Once an authentic thumbnail passes, SHA-256 is persisted in `thumbnail_qa_hashes` and `thumbnails().set` succeeds
    call_counter = {"n": 0}

    def _clean_audit(tp, **kw):
        call_counter["n"] += 1
        return []

    monkeypatch.setattr(qc_mod, "audit_thumbnail_authenticity", _clean_audit)
    sha1 = assert_thumbnail_passes_qa(bad_thumb, meta_path=meta_path)
    assert call_counter["n"] == 1
    stored_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert stored_meta["thumbnail_qa_hashes"]["thumbnail.jpg"] == sha1

    # Second call with identical bytes hits SHA-256 cache (`call_counter['n']` stays 1)
    set_live_youtube_thumbnail("oQr4czJQjGs", bad_thumb, meta_path=meta_path, youtube=mock_yt)
    assert call_counter["n"] == 1
    mock_yt.thumbnails.return_value.set.assert_called_once()










