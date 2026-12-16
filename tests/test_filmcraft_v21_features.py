"""End-to-end unit & FilmCraft v0.21.1 GPU render tests for native vector graphics & 3-camera `.cube` LUTs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from agvs_core.camera_color_match import (
    CAMERA_PROFILES,
    detect_camera_color_profile,
    ensure_agvs_camera_luts,
    export_agvs_filmcraft_effect_presets,
)
from agvs_core.config import find_binary
from agvs_core.filmcraft_graphics import (
    build_batch_graphics_set_command,
    export_agvs_fcgt_templates,
    is_vector_graphic_overlay,
)
from agvs_core.timeline_builder import (
    build_fcproj_document,
    min_rotation_cover_scale_pct,
    polish_and_render_project,
)
from agvs_core.vintage_cards import render_declarative_overlays


def test_camera_profile_detection_and_cube_lut_generation(tmp_path: Path) -> None:
    assert detect_camera_color_profile("DJI_20261212131500_0042_D.MP4") == "dji_action5_10bit"
    assert detect_camera_color_profile("VIDEO_1765571234000.MP4") == "bleequp_rover"
    assert detect_camera_color_profile("IMG_9978.MOV") == "iphone_15_pro"
    assert detect_camera_color_profile("A001_12111729_C032.MOV") == "iphone_15_pro"
    assert detect_camera_color_profile("bookend_intro_4K.mp4") is None
    assert detect_camera_color_profile("IMG_0018.jpg", is_still=True) == "iphone_15_pro_still"
    assert detect_camera_color_profile("IMG_1797202604704.JPG", is_still=True) == "bleequp_rover"
    assert detect_camera_color_profile("LR_Published_4K/06_Stock_Palm_Springs/IMG_4717.jpg", is_still=True) is None
    assert detect_camera_color_profile("P1140848.jpg", is_still=True) is None
    assert detect_camera_color_profile("IMG_9572.jpg", cut={"is_flashback": True}, is_still=True) == "vintage_flashback"
    assert detect_camera_color_profile("DJI_20261212_0001_D.MP4", cut={"color_profile": False}) is None
    assert min_rotation_cover_scale_pct(-2.5) >= 108.0

    lut_paths = ensure_agvs_camera_luts(studio_root=tmp_path)
    assert set(lut_paths.keys()) == set(CAMERA_PROFILES.keys())
    for prof, p in lut_paths.items():
        assert p.exists()
        txt = p.read_text(encoding="utf-8")
        assert "LUT_3D_SIZE 17" in txt
        # 4 header lines + 17^3 (4913) RGB rows = 4917 lines
        assert len(txt.strip().splitlines()) == 4 + 17 ** 3

    preset_pack_path = export_agvs_filmcraft_effect_presets(studio_root=tmp_path, install_to_user_library=False)
    pack = json.loads(preset_pack_path.read_text(encoding="utf-8"))
    assert pack["format"] == "filmcraft.effect-presets"
    assert pack["version"] == 1
    assert len(pack["presets"]) == 5
    assert all(pr["effects"][0]["effect"] == "lumetri" for pr in pack["presets"])


def test_fcgt_templates_and_batch_graphics_set(tmp_path: Path) -> None:
    tpl_paths = export_agvs_fcgt_templates(studio_root=tmp_path, install_to_user_library=False)
    assert len(tpl_paths) == 3
    for tp in tpl_paths:
        doc = json.loads(tp.read_text(encoding="utf-8"))
        assert doc["format"] == "filmcraft.graphicsTemplate"
        assert doc["version"] == 1
        assert doc["canvas"] == [3840, 2160]
        assert len(doc["layers"]) >= 3
        assert len(doc["controls"]) >= 2

    cmd = build_batch_graphics_set_command([101, 102, 103], layer=3, props={"font": "Inter", "size": 58.0})
    assert cmd == {
        "id": "graphics.set",
        "params": {
            "clips": [101, 102, 103],
            "layer": 3,
            "props": {"font": "Inter", "size": 58.0},
        },
    }


def test_vector_overlays_zero_png_clutter_and_png_opt_out(tmp_path: Path) -> None:
    ov_dir = tmp_path / "overlays"
    spec_overlays = [
        {
            "kind": "character_badge",
            "file": "badge_01_cv_link.png",
            "start_s": 0.5,
            "dur_s": 3.5,
            "position": "top_left",
            "accent": "crimson",
            "title": "CV Link · Palm Springs",
            "subtitle": "Warm 67 °F December Ride with Nina",
            "title_ru": "Велотрасса CV Link · Палм-Спрингс",
            "subtitle_ru": "Тёплая декабрьская прогулка с Ниной (+19 °C)",
        },
        {
            "kind": "translation_subtitle",
            "file": "sub_01.png",
            "start_s": 0.6,
            "dur_s": 3.2,
            "spoken": "А кто у нас в новой рубашке?",
            "english": "And who is wearing a brand-new shirt today?",
        },
    ]

    res_vec = render_declarative_overlays(spec_overlays, ov_dir, overlay_render_mode="vector_graphics")
    assert not list(ov_dir.glob("badge_*.png")), "Vector graphics mode must not clutter overlays/ with badge PNGs!"
    # QA #05 (v3.2): V3 translation_subtitle cards ALWAYS render deterministic 4K Pillow PNGs (use_vector_gfx=False)
    assert (ov_dir / "sub_01_en.png").exists()
    assert is_vector_graphic_overlay(res_vec["en"][0])
    assert not is_vector_graphic_overlay(res_vec["en"][1])
    assert res_vec["ru"][0]["vector_graphic"]["title"].startswith("Велотрасса")

    # Explicit PNG fallback still renders raster PNGs on disk
    ov_png_dir = tmp_path / "overlays_png"
    res_png = render_declarative_overlays(spec_overlays, ov_png_dir, overlay_render_mode="png")
    assert (ov_png_dir / "badge_01_cv_link.png").exists()
    assert (ov_png_dir / "badge_01_cv_link_ru.png").exists()
    assert (ov_png_dir / "sub_01_en.png").exists()
    assert not is_vector_graphic_overlay(res_png["en"][0])


def test_fcproj_v19_vector_graphics_and_3cam_luts_headless_render(tmp_path: Path) -> None:
    """Build a schema v19 `.fcproj` with V2/V3 vector graphics + 3-camera `.cube` LUTs and render via `filmcraft-cli`."""
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "overlays"
    proj_dir = tmp_path / "2026-12-13_V21_Render_Probe"
    raw_dir.mkdir()
    ov_dir.mkdir()
    proj_dir.mkdir()

    # Create a real synthetic dark-slate PNG frame + silent MP3 so filmcraft-cli renders real pixels cleanly
    bg_img = Image.new("RGB", (1920, 1080), (34, 48, 66))
    bg_still_path = raw_dir / "bg_frame.png"
    bg_img.save(bg_still_path, "PNG")

    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    dji_mp4 = raw_dir / "DJI_20261213_0001_D.MP4"
    rover_mp4 = raw_dir / "VIDEO_1765600000000.MP4"
    bgm_wav = raw_dir / "bgm_test.wav"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=0x223042:s=1280x720:r=30:d=2.0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(dji_mp4),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=0x2E3F52:s=1280x720:r=30:d=2.0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(rover_mp4),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "5.0", str(bgm_wav)],
        check=True,
        capture_output=True,
    )

    cuts = [
        {"cut_num": 1, "source": dji_mp4.name, "is_still": False, "src_in": 0.0, "dur": 2.0},
        {"cut_num": 2, "source": rover_mp4.name, "is_still": False, "src_in": 0.0, "dur": 2.0},
    ]
    overlays = render_declarative_overlays(
        [
            {
                "kind": "flashback_badge",
                "file": "badge_test.png",
                "start_s": 0.0,
                "dur_s": 3.8,
                "fade_in_s": 0.0,
                "fade_out_s": 0.0,
                "position": "top_left",
                "accent": "crimson",
                "date_event": "FILMCRAFT 0.21.1",
                "title": "Native GPU Vector Graphics",
                "detail": "Zero PNG Clutter · Linear-Light Typography",
            },
            {
                "kind": "translation_subtitle",
                "file": "sub_test.png",
                "start_s": 0.0,
                "dur_s": 3.8,
                "fade_in_s": 0.0,
                "fade_out_s": 0.0,
                "spoken": "Тест векторных субтитров",
                "english": "Crisp vector subtitle card on V3!",
            },
        ],
        ov_dir,
        overlay_render_mode="vector_graphics",
    )["en"]

    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=ov_dir,
        bgm_track=bgm_wav,
        cuts_spec=cuts,
        expanded_overlays=overlays,
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[],
        edition="en",
        seq_w=3840,
        seq_h=2160,
        overlay_render_mode="vector_graphics",
        camera_color_match="auto",
    )
    assert doc["schema_version"] == 19
    assert "luts" in doc["project"]
    lut_ids = {l["id"] for l in doc["project"]["luts"]}
    assert {"lut_agvs_dji_hero", "lut_agvs_rover_match"} <= lut_ids
    # Ensure Zero-Absolute-Path Law in project.luts source_path
    for lut_entry in doc["project"]["luts"]:
        assert not lut_entry["source_path"].startswith("/Users/"), lut_entry["source_path"]

    fcproj_p = proj_dir / f"{proj_dir.name}.fcproj"
    fcproj_p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    polish_and_render_project(fcproj_p, allow_used_music=True, run_essential_sound=False, force_resolution=(3840, 2160))

    polished = json.loads(fcproj_p.read_text(encoding="utf-8"))
    seq = polished["project"]["items"][str(polished["view"]["active_sequence"])]["kind"]["Sequence"]
    v2_clip = seq["video_tracks"][1]["items"][0]
    v3_clip = seq["video_tracks"][2]["items"][0]
    assert v2_clip["scale_to_frame"] is False
    # QA #05 (v3.2): V3 translation_subtitle cards render deterministic 4K Pillow PNGs (never shrunken vector boxes)
    assert v3_clip["scale_to_frame"] is True
    assert any(e["effect"] == "graphic_shape" for e in v2_clip["effects"])
    assert not any(e["effect"] == "graphic_text" for e in v3_clip["effects"])
    assert seq["video_tracks"][0]["items"][0]["effects"][0]["effect"] == "lumetri"
    # Guard against `gpufx.rs:616` CPU Rayon fallback (~800% CPU): V1 lumetri must remain 100% Metal-GPU-capable!
    v1_lum_params = seq["video_tracks"][0]["items"][0]["effects"][0]["params"]
    assert v1_lum_params["look_lut"]["value"]["Text"] == ""
    assert v1_lum_params["input_lut"]["value"]["Text"] == ""
    assert v1_lum_params["curves_on"]["value"]["Bool"] is False
    assert v1_lum_params["wheels_on"]["value"]["Bool"] is False
    assert v1_lum_params["hsl_on"]["value"]["Bool"] is False

    cli_bin = find_binary("filmcraft-cli")
    if cli_bin:
        out_frame = tmp_path / "rendered_v21_frame.png"
        res = subprocess.run(
            [cli_bin, "--project", str(fcproj_p), "render", "--seconds", "1.0", "--out", str(out_frame), "--scale", "0.5"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"filmcraft-cli render failed: {res.stderr}"
        assert out_frame.exists()
        with Image.open(out_frame) as im:
            assert im.size == (1920, 1080)
            # Top-left badge area (around x=140, y=100 at 0.5x scale) and bottom-center V3 area (x=960, y=970)
            # must show bright Warm Parchment pixels (~244, 239, 230), distinct from dark slate background (~34, 48, 66)!
            bg_px = im.getpixel((1750, 500))
            badge_max_r = max(im.getpixel((x, 95))[0] for x in range(100, 400, 15))
            sub_max_r = max(im.getpixel((x, 960))[0] for x in range(700, 1200, 15))
            assert badge_max_r > bg_px[0] + 150, f"Expected Warm Parchment badge on top-left, got max_r={badge_max_r} vs bg {bg_px}"
            assert sub_max_r > bg_px[0] + 150, f"Expected Warm Parchment V3 subtitle at bottom-center, got max_r={sub_max_r} vs bg {bg_px}"


def test_min_rotation_cover_scale_pct_180_and_small_tilt() -> None:
    from agvs_core.timeline_builder import min_rotation_cover_scale_pct

    assert min_rotation_cover_scale_pct(0.0) == 100.0
    assert min_rotation_cover_scale_pct(180.0) == 100.0
    assert min_rotation_cover_scale_pct(-180.0) == 100.0
    assert min_rotation_cover_scale_pct(360.0) == 100.0
    tilt_scale = min_rotation_cover_scale_pct(-2.5)
    assert 105.0 < tilt_scale < 112.0


def test_vector_card_layout_guard_and_scene_equalization(tmp_path: Path) -> None:
    from agvs_core.camera_color_match import compute_per_cut_scene_equalization
    from agvs_core.filmcraft_graphics import (
        assert_vector_graphic_layout_integrity,
        build_vector_badge_layers,
    )

    # Modern action-cam flashback keeps dji_action5_10bit (no dark vintage vignette) unless flashback_grade="vintage"
    assert detect_camera_color_profile("DJI_20261212142632_0014_D.MP4", cut={"is_flashback": True}) == "dji_action5_10bit"
    assert (
        detect_camera_color_profile(
            "DJI_20261212142632_0014_D.MP4",
            cut={"is_flashback": True, "flashback_grade": "vintage"},
        )
        == "vintage_flashback"
    )

    # Valid badges pass layout integrity (both standard and Era-Pill flashback)
    layers_std = build_vector_badge_layers(
        title="REAR MOUNT · HB -> ULTRA-WIDE",
        subtitle="DJI Action 5 Pro + Flexible Mount · 2021 Trek Émonda SLR 9",
    )
    assert_vector_graphic_layout_integrity(layers_std, "Card #1")

    layers_pill = build_vector_badge_layers(
        title="Riding This Exact Whitewater Levee With Nina",
        subtitle="Where the Desert Ravens First Teased a Low-Altitude Race",
        pill_text="DEC 12, 2026 · 48 HOURS EARLIER",
        position="bottom_left",
        accent="amber",
    )
    assert_vector_graphic_layout_integrity(layers_pill, "Flashback Card")

    # Regression guard: setting box_width=0.0 on Title switches to Point-Text baseline mode and must raise ValueError!
    broken_layers = json.loads(json.dumps(layers_std))
    for lyr in broken_layers:
        if lyr.get("effect") == "graphic_text" and lyr["params"]["name"]["value"]["Text"] == "Title":
            lyr["params"]["box_width"]["value"]["Float"] = 0.0
            break
    with pytest.raises(ValueError, match="VECTOR-CARD-GUARD"):
        assert_vector_graphic_layout_integrity(broken_layers, "Broken Point-Text Card")

    # Per-cut scene equalization lifts dark cuts toward sequence median exposure
    dark_img = tmp_path / "IMG_1001.jpg"
    mid_img = tmp_path / "IMG_1002.jpg"
    bright_img = tmp_path / "IMG_1003.jpg"
    Image.new("RGB", (320, 180), (42, 44, 48)).save(dark_img)
    Image.new("RGB", (320, 180), (112, 114, 118)).save(mid_img)
    Image.new("RGB", (320, 180), (118, 120, 124)).save(bright_img)
    eq = compute_per_cut_scene_equalization(
        cuts_spec=[
            {"cut_num": 1, "source": dark_img.name, "is_still": True, "dur": 4.0},
            {"cut_num": 2, "source": mid_img.name, "is_still": True, "dur": 4.0},
            {"cut_num": 3, "source": bright_img.name, "is_still": True, "dur": 4.0},
        ],
        cuts_resolved_paths={1: dark_img, 2: mid_img, 3: bright_img},
        cache_file=tmp_path / ".luma_cache.json",
    )
    assert eq[1]["exposure_delta"] > 0.25
    assert eq[1]["shadows_delta"] > 5.0
