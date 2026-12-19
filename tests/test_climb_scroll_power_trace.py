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
