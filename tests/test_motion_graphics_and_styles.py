"""Tests for `agvs_core.motion_graphics`, `agvs_core.style_extractor`, and `.fcproj` ProRes 4444 `V2` overlay wiring."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from agvs_core.motion_graphics import (
    render_animated_climb_profile_mov,
    render_animated_lower_third_mov,
    render_animated_stat_gauge_mov,
)
from agvs_core.style_extractor import BUILTIN_STYLE_PRESETS, load_style_preset
from agvs_core.vintage_cards import render_declarative_overlays


def _probe_stream(mov_path: Path) -> dict:
    out = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(mov_path)]
    ).decode()
    streams = json.loads(out)["streams"]
    return [s for s in streams if s.get("codec_type") == "video"][0]


def test_builtin_and_custom_style_presets(tmp_path: Path) -> None:
    for preset_name in BUILTIN_STYLE_PRESETS:
        st = load_style_preset(preset_name, studio_root=tmp_path)
        assert len(st["card_bg_rgba"]) == 4
        assert len(st["accent_primary_rgba"]) == 4

    custom_dir = tmp_path / "03_Style_Presets"
    custom_dir.mkdir(parents=True)
    (custom_dir / "ef_pink.json").write_text(
        json.dumps({"card_bg_rgba": [20, 18, 28, 232], "accent_primary_rgba": "#FF2E93", "corner_radius_px": 18}),
        encoding="utf-8",
    )
    loaded = load_style_preset("ef_pink", studio_root=tmp_path)
    assert loaded["accent_primary_rgba"] == (255, 46, 147, 255)
    assert loaded["corner_radius_px"] == 18


def test_render_all_three_prores4444_alpha_overlays(tmp_path: Path) -> None:
    # 1. Animated Climb Profile (Metric RU)
    climb_mov = tmp_path / "climb_ru.mov"
    render_animated_climb_profile_mov(
        {
            "dur_s": 2.0,
            "title_ru": "ПОДЪЁМ W PANORAMA HILL",
            "elevations_m": [185.0, 192.0, 204.0, 218.0, 235.0],
            "distance_km": 1.04,
            "style_preset": "tdf_broadcast_dark",
        },
        climb_mov,
        lang="ru",
        canvas_size=(960, 540),
        fps=15,
    )
    st_climb = _probe_stream(climb_mov)
    assert st_climb["codec_name"] == "prores"
    assert "yuva444p" in st_climb["pix_fmt"]
    assert st_climb["width"] == 960 and st_climb["height"] == 540

    # 2. Animated Stat Gauge (EN w/ Comparison Bar)
    gauge_mov = tmp_path / "gauge_en.mov"
    render_animated_stat_gauge_mov(
        {
            "dur_s": 2.0,
            "title": "STRAVA SEGMENT · MCCLELLAN DIP",
            "pill": "22s FASTER",
            "value": 431,
            "unit": "W AVG",
            "subtitle": "0:33 vs 0:55 Pre-Trip",
            "bar_ratio": 0.88,
            "compare_ratio": 0.48,
            "compare_label": "Pre-Mallorca: 208 W",
            "style_preset": "gcn_clean_crimson",
        },
        gauge_mov,
        lang="en",
        canvas_size=(960, 540),
        fps=15,
    )
    st_gauge = _probe_stream(gauge_mov)
    assert st_gauge["codec_name"] == "prores"
    assert "yuva444p" in st_gauge["pix_fmt"]

    # 3. Animated Kinetic Lower Third
    lt_mov = tmp_path / "lt_en.mov"
    render_animated_lower_third_mov(
        {
            "dur_s": 2.0,
            "title": "THE WILLOWS HISTORIC INN",
            "subtitle": "Palm Springs Foothills · 1924",
            "style_preset": "vintage_parchment",
        },
        lt_mov,
        lang="en",
        canvas_size=(960, 540),
        fps=15,
    )
    st_lt = _probe_stream(lt_mov)
    assert st_lt["codec_name"] == "prores"
    assert "yuva444p" in st_lt["pix_fmt"]


def test_declarative_overlays_expansion_for_animated_mov(tmp_path: Path) -> None:
    ov_dir = tmp_path / "overlays"
    res = render_declarative_overlays(
        [
            {
                "kind": "animated_stat_gauge",
                "file": "pr_gauge.mov",
                "start_s": 10.0,
                "dur_s": 2.0,
                "fps": 12,
                "render_size": [640, 360],
                "title": "O'DONNELL DASH",
                "title_ru": "УЧАСТОК O'DONNELL DASH",
                "pill": "ALL-TIME PR",
                "pill_ru": "ЛИЧНЫЙ РЕКОРД",
                "value": 657,
                "unit": "W PEAK",
                "unit_ru": "ВТ ПИК",
            }
        ],
        ov_dir,
    )
    assert isinstance(res, dict)
    assert (ov_dir / "pr_gauge.mov").exists()
    assert (ov_dir / "pr_gauge_ru.mov").exists()
    en_item = res["en"][0]
    ru_item = res["ru"][0]
    assert en_item["file"] == "pr_gauge.mov"
    assert ru_item["file"] == "pr_gauge_ru.mov"
    assert en_item["fade_in_s"] == 0.0 and en_item["fade_out_s"] == 0.0
