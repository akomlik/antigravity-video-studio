"""Smoke tests for the live effort overlays `animated_power_trace` and `animated_climb_scroll`."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agvs_core.config import find_binary
from agvs_core.motion_graphics import render_animated_climb_scroll_mov, render_animated_power_trace_mov


def _synthetic_climb(n: int = 240) -> list[dict]:
    pts = []
    for i in range(n):
        pts.append(
            {
                "time": float(i),
                "_tot_m": i * 6.0,
                "dist_km": i * 0.006,
                "ele": 400.0 + i * 0.35,
                "ele_m": 400 + int(i * 0.35),
                "pwr": 150 + (i % 40) * 3,
            }
        )
    return pts


def _frame_count(mov: Path) -> int:
    ffprobe = find_binary("ffprobe") or "ffprobe"
    out = subprocess.check_output(
        [ffprobe, "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(mov)]
    )
    return int(out.decode().strip())


@pytest.mark.parametrize("renderer", [render_animated_power_trace_mov, render_animated_climb_scroll_mov])
def test_effort_cards_render_with_montage_windows(tmp_path: Path, renderer) -> None:
    ov = {
        "start_idx": 0,
        "end_idx": 239,
        "ftp_w": 198,
        "dur_s": 3.0,
        "title": "TEST CLIMB",
        "windows": [
            {"t0": 0.0, "t1": 1.5, "lap0": 10.0, "lap1": 11.5},
            {"t0": 1.5, "t1": 3.0, "lap0": 120.0, "lap1": 121.5},
        ],
        "position": "bottom_right",
    }
    out = tmp_path / "card.mov"
    renderer(ov, out, gpx_points=_synthetic_climb(), lang="en", canvas_size=(640, 360), fps=10)
    assert out.exists() and out.stat().st_size > 0
    assert _frame_count(out) == 30


def test_effort_cards_reject_tiny_gpx_slice(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        render_animated_climb_scroll_mov({"start_idx": 0, "end_idx": 5}, tmp_path / "x.mov", gpx_points=_synthetic_climb(), canvas_size=(320, 180), fps=5)
    with pytest.raises(ValueError):
        render_animated_power_trace_mov({"start_idx": 0, "end_idx": 2}, tmp_path / "y.mov", gpx_points=_synthetic_climb(), canvas_size=(320, 180), fps=5)


def test_edge1040_portrait_and_athlete_zones(tmp_path: Path):
    from PIL import Image
    from agvs_core.athlete_zones import (
        hr_zone_key,
        power_zone_key,
        render_edge1040_flat_hud_image,
        sync_athlete_zones_from_markdown,
    )
    from agvs_core.motion_graphics import render_animated_climb_scroll_mov, render_animated_course_map_mov

    parsed = sync_athlete_zones_from_markdown(
        "**Threshold Power (TP / FTP):** 198 W | **Lower Threshold Power (LTP):** 151 W | **High Intensity Energy (HIE):** 19.0 kJ | **Peak Power (PP):** 821 W | LTHR: **134 bpm** | Cycling Max HR: **157 bpm**",
        save_cache=False,
    )
    assert parsed["ftp_w"] == 198.0 and parsed["ltp_w"] == 151.0 and parsed["hie_j"] == 19000.0 and parsed["pp_w"] == 821.0 and parsed["lthr_bpm"] == 134.0
    assert power_zone_key(95, 198) == "grey"
    assert power_zone_key(145, 198) == "blue"
    assert power_zone_key(185, 198) == "green"
    assert power_zone_key(220, 198, mpa_w=800) == "yellow"
    assert power_zone_key(295, 198, mpa_w=770) == "orange"
    assert power_zone_key(490, 198, mpa_w=740) == "red"
    assert power_zone_key(745, 198, mpa_w=740) == "purple"
    assert hr_zone_key(98, 134) == "grey"
    assert hr_zone_key(128, 134) == "green"
    assert hr_zone_key(150, 134) == "red"
    assert hr_zone_key(158, 134) == "purple"

    im_l = render_edge1040_flat_hud_image(
        {"spd_mph": 16.4, "pwr_3s": 154, "hr": 122, "ele_ft": 510},
        canvas_size=(960, 540), layout="landscape", position="bottom_right", ss=1,
    )
    im_p = render_edge1040_flat_hud_image(
        {"spd_mph": 16.4, "pwr_3s": 154, "hr": 122, "ele_ft": 510},
        canvas_size=(960, 540), layout="portrait", position="bottom_right", ss=1,
    )
    assert im_l.getpixel((40, 40))[3] == 0
    assert im_l.getpixel((960 - 60, 540 - 50))[3] == 255
    assert im_p.getpixel((960 - 60, 540 - 60))[3] == 255

    pts = [{**pt, 'lat': 33.76 + idx * 0.0005, 'lon': -116.54 + idx * 0.0004, 'dist_mi': pt['dist_km'] / 1.609344} for idx, pt in enumerate(_synthetic_climb(60))]
    mov_p = tmp_path / "portrait_climb.mov"
    render_animated_climb_scroll_mov(
        {"start_idx": 0, "end_idx": 59, "dur_s": 2.0, "layout": "portrait", "title": "ANDREAS HILL"},
        mov_p, gpx_points=pts, canvas_size=(640, 360), fps=10,
    )
    assert mov_p.exists() and mov_p.stat().st_size > 4096

    mov_m = tmp_path / "course_map.mov"
    render_animated_course_map_mov(
        {"start_idx": 0, "end_idx": 59, "dur_s": 2.0, "scene_label": "Andreas Hill"},
        mov_m, gpx_points=pts, canvas_size=(640, 360), fps=10,
    )
    assert mov_m.exists() and mov_m.stat().st_size > 4096

    from agvs_core.athlete_zones import compute_segment_summary_stats, render_lap_summary_card_image
    st = compute_segment_summary_stats(pts, 0, 59)
    im_sum = render_lap_summary_card_image(
        title="ANDREAS HILL CLIMB",
        subtitle="3-Way Junction -> Overlook",
        lap_badge="LAP #6 · CLIMB SUMMARY",
        stats=st,
        canvas_size=(960, 540),
    )
    assert im_sum.size == (960, 540) and im_sum.getpixel((480, 270))[3] == 255


def test_generic_xert_sprint_and_1m_interval_hud(tmp_path: Path) -> None:
    """Verify generic `[lap_start - 5s .. lap_end + 5s]` Xert power-over-time HUD (`10s -> 20s`, `60s -> 70s`)."""
    pts = []
    for s in range(100):
        if 10 <= s <= 20:
            pw = 840 if s == 13 else 620
        elif 25 <= s <= 85:
            pw = 340
        else:
            pw = 120
        pts.append({"time": float(s), "pwr": pw, "spd_mph": 24.5 if pw > 300 else 17.0, "hr": 128})

    # 1. 10s sprint (`lap_start_idx=10, lap_end_idx=20`) -> 20s window (`[5..25]`) with 840W Breakthrough Purple
    mov_20 = tmp_path / "sprint_20s.mov"
    render_animated_power_trace_mov(
        {
            "lap_start_idx": 10,
            "lap_end_idx": 20,
            "pre_pad_s": 5.0,
            "post_pad_s": 5.0,
            "dur_s": 2.0,
            "title": "SPRINT 2 · 10S INTERVAL",
            "title_ru": "СПРИНТ 2 · ИНТЕРВАЛ 10 С",
        },
        mov_20,
        gpx_points=pts,
        lang="en",
        canvas_size=(640, 360),
        fps=5,
    )
    assert mov_20.exists() and _frame_count(mov_20) == 10

    # 2. Generic 1-minute (`60s`) interval (`lap_start_idx=25, lap_end_idx=85`) -> 70s window (`[20..90]`) in RU + portrait
    mov_70_ru = tmp_path / "interval_70s_ru.mov"
    render_animated_power_trace_mov(
        {
            "lap_start_idx": 25,
            "lap_end_idx": 85,
            "pre_pad_s": 5.0,
            "post_pad_s": 5.0,
            "dur_s": 2.0,
            "layout": "portrait",
            "title": "1M VO2MAX",
            "title_ru": "ИНТЕРВАЛ 1 МИН",
        },
        mov_70_ru,
        gpx_points=pts,
        lang="ru",
        canvas_size=(640, 360),
        fps=5,
    )
    assert mov_70_ru.exists() and _frame_count(mov_70_ru) == 10
