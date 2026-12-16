"""Unit tests for AGVS v3.3 Cinema Enhancements: Polaroid Pop-Ins, Vocal-vs-VO Guard, Epilogue/9:16 QA Guards & Music-Swell Finder."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

from PIL import Image

from agvs_core.audio_dsp import (
    build_bgm_vo_midrange_duck_filter,
    build_vocal_stem_duck_blend_weights,
    is_vocal_bgm_track,
    resolve_epidemic_instrumental_stem,
)
from agvs_core.ingest_sync import detect_scenic_music_swell_opportunities
from agvs_core.qa_critic import (
    _build_cold_eyes_critic_prompt,
    apply_qa_patches_to_timeline_spec,
    run_deterministic_qa_audit,
)
from agvs_core.timeline_builder import ensure_polaroid_popin_shutter_sfx
from agvs_core.vintage_cards import render_declarative_overlays


def test_polaroid_popin_rendering_and_speech_safe_shutter_sfx(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "overlays"
    raw_dir.mkdir()
    ov_dir.mkdir()

    photo_p = raw_dir / "IMG_MENU.JPG"
    Image.new("RGB", (1600, 1200), (195, 145, 95)).save(photo_p, "JPEG")

    overlays_spec = [
        {
            "kind": "polaroid_popin",
            "file": "popin_menu.png",
            "source_image": "IMG_MENU.JPG",
            "start_s": 12.0,
            "dur_s": 3.5,
            "position": "top_right",
            "caption": "Es Port Chalkboard · 29.2 MPH Approach",
            "caption_ru": "Меню кафе Эс Порт",
        },
        {
            "kind": "polaroid_popin",
            "file": "popin_during_vo.png",
            "source_image": "IMG_MENU.JPG",
            "start_s": 25.0,
            "dur_s": 3.5,
            "position": "bottom_left",
            "caption": "During Narration",
        },
    ]

    rendered = render_declarative_overlays(
        overlays_spec,
        ov_dir,
        raw_dir=raw_dir,
        canvas_size=(1280, 720),
    )
    assert isinstance(rendered, dict)
    assert (ov_dir / "popin_menu.png").exists()
    assert (ov_dir / "popin_menu_ru.png").exists()

    with Image.open(ov_dir / "popin_menu.png") as im:
        assert im.size == (1280, 720)
        assert im.mode == "RGBA"
        alpha_hist = im.getchannel("A").histogram()
        transparent_ratio = alpha_hist[0] / float(1280 * 720)
        # Polaroid inset preserves > 70% open 4K road video air!
        assert 0.70 <= transparent_ratio <= 0.96

    # Shutter SFX fires at 12.0s (VO-free musical swell) but is suppressed at 25.0s (inside active VO cue)
    sfx_out = ensure_polaroid_popin_shutter_sfx(
        overlays_spec,
        sfx_cues=[],
        vo_cues=[{"id": "vo_1", "start_s": 24.0, "max_dur_s": 5.0}],
    )
    assert len(sfx_out) == 1
    assert sfx_out[0]["start_s"] == 12.0
    assert sfx_out[0]["align_peak"] is True


def test_vocal_bgm_instrumental_stem_resolution_and_1_to_3khz_presence_carve(tmp_path: Path):
    assert is_vocal_bgm_track("personal_music/Michael Shynes/Wild Desire/01 Wild Desire.mp3") is True
    assert is_vocal_bgm_track("03_Punchy_Climbs/128bpm_Aggressive_GetBackInstrument_ES_Clandestyne.mp3") is False
    assert is_vocal_bgm_track("01_Rolling_Cadence/115bpm_VocalAnthem_ES_Artist.mp3") is True

    # 1. Vocal song WITHOUT stems -> applies dual-formant 1.0–3.2 kHz (`1450 Hz` & `2650 Hz`) `-3.5 dB` carve under speech
    eq_no_stem = build_bgm_vo_midrange_duck_filter(
        [(5.0, 11.0)],
        "personal_music/Michael Shynes/Wild Desire/01 Wild Desire.mp3",
        total_dur_s=30.0,
    )
    assert "f=1450" in eq_no_stem and "g=-3.5" in eq_no_stem
    assert "f=2650" in eq_no_stem
    assert "between(t," in eq_no_stem

    # 2. Vocal Epidemic Sound song WITH `<stem>_INSTRUMENTS.mp3` sibling -> resolves stem & skips destructive vocal EQ carve
    vocal_mp3 = tmp_path / "118bpm_Indie_WildRoadVocal_ES_Band.mp3"
    inst_mp3 = tmp_path / "118bpm_Indie_WildRoadVocal_ES_Band_INSTRUMENTS.mp3"
    vocal_mp3.write_bytes(b"FULL_VOCAL")
    inst_mp3.write_bytes(b"INST_ONLY")

    resolved = resolve_epidemic_instrumental_stem(vocal_mp3)
    assert resolved == inst_mp3
    eq_with_stem = build_bgm_vo_midrange_duck_filter([(5.0, 11.0)], vocal_mp3, total_dur_s=30.0)
    assert "f=1450" not in eq_with_stem

    full_w, inst_w = build_vocal_stem_duck_blend_weights([(5.0, 10.0)])
    assert full_w != "1.0"
    assert "1.0-(" in inst_w


def test_qa_critic_epilogue_chronology_reversal_vertical_side_clones_and_lens_droplet_prompt(tmp_path: Path):
    proj_dir = tmp_path / "2026-10-02_Estellencs_Test"
    (proj_dir / "overlays").mkdir(parents=True)

    manifest = {
        "media_inventory": [
            {
                "filename": "DJI_CLIMB_DAY.MP4",
                "media_type": "video",
                "width": 3840,
                "height": 2160,
                "duration_s": 60.0,
                "creation_time_utc": "2026-10-02T11:30:00Z",
                "editorial": {"speed_mph": 15.5, "phase": "Climb_Effort", "in_gpx_ride_window": True},
            },
            {
                "filename": "IMG_VERT_IPHONE.MOV",
                "media_type": "video",
                "width": 1080,
                "height": 1920,
                "duration_s": 12.0,
                "creation_time_utc": "2026-10-02T13:00:00Z",
                "editorial": {"speed_mph": 0.0, "phase": "Cafe_Or_Vista_Stop", "in_gpx_ride_window": True},
            },
            {
                "filename": "IMG_ESTELLENCS_WALK.MOV",
                "media_type": "video",
                "width": 3840,
                "height": 2160,
                "duration_s": 20.0,
                "creation_time_utc": "2026-10-02T16:45:00Z",
                "editorial": {"speed_mph": 1.2, "phase": "Cafe_Or_Vista_Stop", "in_gpx_ride_window": False},
            },
        ]
    }
    manifest_p = proj_dir / "project_manifest.json"
    manifest_p.write_text(json.dumps(manifest), encoding="utf-8")

    spec = {
        "project_name": proj_dir.name,
        "primary_language": "en",
        "low_res_broll_mode": "side_clone",
        "cuts": [
            {"cut_num": 1, "source": "DJI_CLIMB_DAY.MP4", "is_still": False, "src_in": 0.0, "dur": 18.0},
            {"cut_num": 2, "source": "IMG_VERT_IPHONE.MOV", "is_still": False, "src_in": 0.0, "dur": 6.0, "vertical_framing": "side_clone"},
            {"cut_num": 3, "source": "IMG_ESTELLENCS_WALK.MOV", "is_still": False, "src_in": 0.0, "dur": 6.0},
            # Bug #3: Jumps 5 hours backward from evening village walk to daytime Ma-10 climbing!
            {"cut_num": 4, "source": "DJI_CLIMB_DAY.MP4", "is_still": False, "src_in": 25.0, "dur": 5.0, "allow_out_of_order": True},
        ],
    }
    spec_p = proj_dir / "timeline_spec.json"
    spec_p.write_text(json.dumps(spec, indent=2), encoding="utf-8")

    prompt = _build_cold_eyes_critic_prompt(proj_dir.name, "en", [], spec)
    assert "persistent_lens_droplet_or_smudge" in prompt
    assert "unblurred_vertical_side_clones" in prompt
    assert "epilogue_chronology_reversal" in prompt

    det = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    dtypes = {d.defect_type for d in det}
    assert "epilogue_chronology_reversal" in dtypes
    assert "unblurred_vertical_side_clones" in dtypes

    healed_res = apply_qa_patches_to_timeline_spec(spec_p, det, manifest_path=manifest_p)
    assert healed_res["spec_mutated"] is True
    healed_spec = json.loads(spec_p.read_text(encoding="utf-8"))

    # Cut 4 (backward daytime highway cut after evening walk) dropped; Cut 2 vertical video healed to blurred pip_card
    assert len(healed_spec["cuts"]) == 3
    assert healed_spec["low_res_broll_mode"] == "pip_card"
    c2 = next(c for c in healed_spec["cuts"] if c["source"] == "IMG_VERT_IPHONE.MOV")
    assert c2["vertical_framing"] == "pip_card"
    assert c2["backdrop_blur_sigma"] >= 42.0


def test_detect_scenic_music_swell_opportunities_climbs_and_winding_descents():
    base_t = dt.datetime(2026, 12, 14, 17, 0, 0, tzinfo=dt.timezone.utc)
    gpx_pts: list[dict] = []

    lat, lon, dist_km, ele_m = 33.8000, -116.5000, 0.0, 200.0
    # Segment 1 (0..100s): Straight, flat 15 mph boulevard -> MUST NOT trigger scenic swell
    for s in range(0, 100, 2):
        step_m = 6.7 * 2
        lat += step_m / 111111.0
        dist_km += step_m / 1000.0
        gpx_pts.append({
            "time": base_t + dt.timedelta(seconds=s),
            "lat": lat,
            "lon": lon,
            "ele": ele_m,
            "dist_km": round(dist_km, 4),
            "speed_kmh": 24.1,
            "gradient_pct": 0.2,
        })

    # Segment 2 (200..300s): Switchback climb (+6.8% grade, 10 mph, zigzagging hairpins)
    heading_rad = 0.0
    for s in range(200, 300, 2):
        if (s - 200) % 20 == 0 and s > 200:
            heading_rad += math.radians(110.0 if ((s - 200) // 20) % 2 == 1 else -110.0)
        step_m = 4.5 * 2
        lat += (step_m * math.cos(heading_rad)) / 111111.0
        lon += (step_m * math.sin(heading_rad)) / (111111.0 * math.cos(math.radians(lat)))
        dist_km += step_m / 1000.0
        ele_m += step_m * 0.068
        gpx_pts.append({
            "time": base_t + dt.timedelta(seconds=s),
            "lat": lat,
            "lon": lon,
            "ele": round(ele_m, 2),
            "dist_km": round(dist_km, 4),
            "speed_kmh": 16.2,
            "gradient_pct": 6.8,
        })

    # Segment 3 (400..490s): Fast winding canyon descent (-5.6% grade, 31 mph, sweeping S-curves)
    for s in range(400, 490, 2):
        heading_rad += math.radians(14.0 * math.sin((s - 400) / 7.0))
        step_m = 13.9 * 2
        lat += (step_m * math.cos(heading_rad)) / 111111.0
        lon += (step_m * math.sin(heading_rad)) / (111111.0 * math.cos(math.radians(lat)))
        dist_km += step_m / 1000.0
        ele_m -= step_m * 0.056
        gpx_pts.append({
            "time": base_t + dt.timedelta(seconds=s),
            "lat": lat,
            "lon": lon,
            "ele": round(ele_m, 2),
            "dist_km": round(dist_km, 4),
            "speed_kmh": 50.0,
            "gradient_pct": -5.6,
        })

    media_items = [
        {
            "filename": "DJI_FLAT_STRAIGHT.MP4",
            "media_type": "video",
            "duration_s": 95.0,
            "creation_time_utc": "2026-12-14T17:00:00Z",
        },
        {
            "filename": "DJI_SWITCHBACK_CLIMB.MP4",
            "media_type": "video",
            "duration_s": 95.0,
            "creation_time_utc": "2026-12-14T17:03:20Z",
        },
        {
            "filename": "VIDEO_CLIMB_REAR.MP4",
            "media_type": "video",
            "duration_s": 90.0,
            "creation_time_utc": "2026-12-14T17:03:22Z",
        },
        {
            "filename": "DJI_CANYON_DESCENT.MP4",
            "media_type": "video",
            "duration_s": 86.0,
            "creation_time_utc": "2026-12-14T17:06:40Z",
        },
    ]
    overlaps = [
        {"clip_a": "DJI_SWITCHBACK_CLIMB.MP4", "clip_b": "VIDEO_CLIMB_REAR.MP4", "overlap_duration_s": 85.0}
    ]

    opps = detect_scenic_music_swell_opportunities(media_items, gpx_pts, multi_camera_overlaps=overlaps)
    clips_found = {o["clip"]: o for o in opps}

    assert "DJI_FLAT_STRAIGHT.MP4" not in clips_found
    assert "DJI_CANYON_DESCENT.MP4" in clips_found
    assert clips_found["DJI_CANYON_DESCENT.MP4"]["kind"] == "dynamic_descent"
    assert "~30 MPH" in clips_found["DJI_CANYON_DESCENT.MP4"]["recommendation"]

    assert "DJI_SWITCHBACK_CLIMB.MP4" in clips_found
    assert clips_found["DJI_SWITCHBACK_CLIMB.MP4"]["kind"] == "scenic_climb"
    assert clips_found["DJI_SWITCHBACK_CLIMB.MP4"]["companion_overlap_clip"] == "VIDEO_CLIMB_REAR.MP4"
