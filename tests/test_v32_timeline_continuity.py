"""Unit tests for AGVS v3.2 Timeline Continuity, IDR-safe Subclips, Audio Clamping, Silence-Valley Guard, VO-Peak Sync & Cross-Worker Hooks."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

import agvs_core.ai_creative as ai_creative_mod
import agvs_core.ingest_sync as ingest_sync_mod
import agvs_core.timeline_builder as tb
from agvs_core.timeline_builder import (
    A1_BOUNDARY_FADE_S,
    MAX_OUTRO_DIP_TO_BLACK_S,
    MIN_OUTRO_READABLE_HOLD_S,
    TICKS_PER_SEC,
    MidGopStreamCopyError,
    MidWordCutChopError,
    VOTelemetryPeakSyncError,
    assert_no_mid_gop_stream_copy,
    attach_bookend_cuts_if_needed,
    build_fcproj_document,
    build_idr_safe_seek_args,
    clamp_and_assert_audio_tracks_to_v1,
    clamp_bgm_tracks_to_duration,
    ensure_final_speech_cut_silence_valley,
    extract_cited_telemetry_metrics,
    extract_idr_safe_video_subclip,
    make_bgm_ducking_effects,
    polish_and_render_project,
    render_dual_cam_composites,
    resolve_split_screen_panel_labels,
    verify_and_align_vo_telemetry_peaks,
)


def test_build_idr_safe_seek_args_and_mid_gop_stream_copy_ban(tmp_path: Path) -> None:
    # 1. IDR-safe seek pre-rolls >= 2.0s prior to src_in and returns exact post-decode trim offset
    pre_args, rel_in = build_idr_safe_seek_args(src_in=124.0, dur=4.3, pre_roll_s=2.0, tail_pad_s=0.5)
    assert pre_args == ["-ss", "122.000", "-t", "6.800"]
    assert rel_in == pytest.approx(2.0)

    # Near clip head (src_in < 2.0s), seeks from 0.0s with zero -ss jump
    pre_head, rel_head = build_idr_safe_seek_args(src_in=0.8, dur=3.0, pre_roll_s=2.0, tail_pad_s=0.5)
    assert "-ss" not in pre_head
    assert rel_head == pytest.approx(0.8)

    # 2. Mid-GOP stream-copy slicing is strictly banned
    with pytest.raises(MidGopStreamCopyError):
        assert_no_mid_gop_stream_copy(["ffmpeg", "-ss", "124.0", "-i", "in.mp4", "-t", "4.3", "-c:v", "copy", "out.mp4"])
    with pytest.raises(MidGopStreamCopyError):
        assert_no_mid_gop_stream_copy(["ffmpeg", "-i", "in.mp4", "-t", "4.3", "-c", "copy", "out.mp4"])

    # Full-stream 0.0s audio/subtitle remuxing remains allowed
    assert_no_mid_gop_stream_copy([
        "ffmpeg", "-y", "-i", "master_4k.mp4", "-i", "full_audio_en.m4a",
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy", "final.mp4",
    ])

    # 3. extract_idr_safe_video_subclip uses frame-accurate trim + VideoToolbox closed GOP (-g 30)
    cmd = extract_idr_safe_video_subclip(
        tmp_path / "DJI_0017.MP4",
        tmp_path / "sub_0017.mp4",
        src_in=124.0,
        dur=4.3,
        rotation_deg=180.0,
        dry_run=True,
    )
    cmd_str = " ".join(cmd)
    assert "-ss 122.000" in cmd_str
    assert "trim=start=2.000:duration=4.300,setpts=PTS-STARTPTS,hflip,vflip," in cmd_str
    assert "hevc_videotoolbox" in cmd and "-g" in cmd
    assert "copy" not in cmd


def test_dual_cam_split_screen_idr_seek_and_panel_labels_and_cache_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "overlays"
    raw_dir.mkdir()
    ov_dir.mkdir()
    (raw_dir / "DJI_0014_D.MP4").write_bytes(b"\x00" * 1024)
    (raw_dir / "DJI_0018_D.MP4").write_bytes(b"\x00" * 1024)

    # Pre-populate a stale unlabeled dualcam MP4 with legacy pre-v3.2 sha256 hash
    out_mp4 = ov_dir / "dualcam_hb_vs_wide_lean_4K.mp4"
    out_mp4.write_bytes(b"\x00" * 150_000)
    comp = {
        "output_file": "dualcam_hb_vs_wide_lean_4K.mp4",
        "mode": "split_screen",
        "source_a": "DJI_0014_D.MP4",
        "src_in_a": 171.5,
        "rotation_deg_a": 180.0,
        "source_b": "DJI_0018_D.MP4",
        "src_in_b": 40.5,
        "rotation_deg_b": 180.0,
        "dur": 7.3,
    }
    import hashlib
    legacy_hash = hashlib.sha256(json.dumps(comp, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    (ov_dir / ".dualcam_hb_vs_wide_lean_4K.sha256").write_text(legacy_hash, encoding="utf-8")

    assert resolve_split_screen_panel_labels(comp) == ("HB · LOCKED", "WIDE · LEAN")
    assert resolve_split_screen_panel_labels({**comp, "label_a": "LEFT · HB", "label_b": "RIGHT · WIDE"}) == (
        "LEFT · HB",
        "RIGHT · WIDE",
    )
    assert resolve_split_screen_panel_labels({**comp, "labels": False}) is None

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        captured_cmds.append([str(x) for x in cmd])
        out_mp4.write_bytes(b"\x01" * 160_000)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(tb.subprocess, "run", _fake_run)
    render_dual_cam_composites([comp], raw_dir=raw_dir, overlays_dir=ov_dir)

    # Stale legacy hash invalidated -> rebuilt with IDR pre-seek + 4K panel labels PNG overlay
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    joined = " ".join(cmd)
    assert "-ss 169.500" in joined
    assert "-ss 38.500" in joined
    assert "[0:v]trim=start=2.000:duration=7.300,setpts=PTS-STARTPTS" in joined
    assert "[1:v]trim=start=2.000:duration=7.300,setpts=PTS-STARTPTS" in joined
    assert "[vsplit][3:v]overlay=0:0" in joined
    labels_png = ov_dir / ".dualcam_hb_vs_wide_lean_4K_panel_labels_4K.png"
    assert labels_png.exists() and labels_png.stat().st_size > 1000

    # Second call with identical labels hits v3.2 cache (0 subprocess calls)
    render_dual_cam_composites([comp], raw_dir=raw_dir, overlays_dir=ov_dir)
    assert len(captured_cmds) == 1

    # Changing label text invalidates .sha256 cache and rebuilds
    render_dual_cam_composites([{**comp, "label_a": "HB · FLAT"}], raw_dir=raw_dir, overlays_dir=ov_dir)
    assert len(captured_cmds) == 2


def test_ingest_and_ai_creative_idr_safe_frame_seeks_and_luma_fade_sanitization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ff_calls: list[list[str]] = []

    def _mock_ff(cmd: list[str], **_kw: Any) -> Any:
        import random

        from PIL import Image

        ff_calls.append([str(x) for x in cmd])
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        rnd = random.Random(7)
        im = Image.new("RGB", (64, 36))
        im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(64 * 36)])
        im.save(cmd[-1], format="JPEG", quality=90)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ai_creative_mod.subprocess, "run", _mock_ff)
    monkeypatch.setattr(ingest_sync_mod.subprocess, "run", _mock_ff)

    vid = tmp_path / "DJI_0017.MP4"
    vid.write_bytes(b"\x00" * 512)
    ai_creative_mod.extract_16x9_frame(vid, tmp_path / "frame.jpg", timestamp_sec=12.4)
    assert len(ff_calls) == 1
    c0 = ff_calls[0]
    i_idx = c0.index("-i")
    # Pre-input coarse seek 10.400s BEFORE -i, and post-input exact seek 2.000s AFTER -i
    assert c0[c0.index("-ss") + 1] == "10.400" and c0.index("-ss") < i_idx
    post_ss_idx = c0.index("-ss", i_idx)
    assert c0[post_ss_idx + 1] == "2.000"

    ff_calls.clear()
    ingest_sync_mod.generate_video_proxy_thumb(vid, tmp_path / ".proxies", duration_s=40.0)
    # v3.4 low-memory design: head + 25% thumb + 6 single-frame tiles (accurate `-ss` before `-i`, `-threads 1`),
    # stitched in-memory by Pillow instead of one 6-input 3 GB `filter_complex` HEVC graph.
    assert len(ff_calls) == 8
    for tile_cmd in ff_calls[2:]:
        assert "-threads" in tile_cmd and tile_cmd[tile_cmd.index("-threads") + 1] == "1"
        assert tile_cmd.index("-ss") < tile_cmd.index("-i")
        assert "-filter_complex" not in tile_cmd
    strip_jpg = tmp_path / ".proxies" / "DJI_0017_strip.jpg"
    assert strip_jpg.exists()
    from PIL import Image

    with Image.open(strip_jpg) as sheet_im:
        assert sheet_im.size == (64 * 3, 36 * 2)

    # Auto-generated luma_fade transitions across still->video cycles must be sanitized to cross_dissolve
    raw_dir = tmp_path / "raw_tr"
    ov_dir = tmp_path / "ov_tr"
    proj_dir = tmp_path / "proj_tr"
    for d in (raw_dir, ov_dir, proj_dir):
        d.mkdir()
    for fn in ("s1.jpg", "v1.mp4", "s2.jpg", "v2.mp4", "s3.jpg", "v3.mp4", "bgm.mp3"):
        (raw_dir / fn).write_bytes(b"\x00" * 256)

    cuts = [
        {"cut_num": 1, "source": "s1.jpg", "is_still": True, "dur": 4.4},
        {"cut_num": 2, "source": "v1.mp4", "is_still": False, "src_in": 10.0, "dur": 4.4},
        {"cut_num": 3, "source": "s2.jpg", "is_still": True, "dur": 4.4},
        {"cut_num": 4, "source": "v2.mp4", "is_still": False, "src_in": 20.0, "dur": 4.4},
        {"cut_num": 5, "source": "s3.jpg", "is_still": True, "dur": 4.4},
        {"cut_num": 6, "source": "v3.mp4", "is_still": False, "src_in": 124.0, "dur": 4.3},
    ]
    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=ov_dir,
        bgm_track=raw_dir / "bgm.mp3",
        cuts_spec=cuts,
        expanded_overlays=[],
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[],
        dimension_lookup=lambda _p, _s: (3840, 2160),
        duration_lookup=lambda _p: 180.0,
    )
    seq = doc["project"]["items"][str(doc["view"]["active_sequence"])]["kind"]["Sequence"]
    tr_names = [t["effect"]["effect"] for t in seq["video_tracks"][0]["transitions"]]
    assert "luma_fade" not in tr_names
    assert "cross_dissolve" in tr_names


def test_audio_tracks_strictly_clamped_to_total_v1_ticks_and_outro_readable_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "overlays"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, ov_dir, proj_dir):
        d.mkdir()
    for fn in ("clip1.mp4", "bgm1.mp3", "bgm2.mp3"):
        (raw_dir / fn).write_bytes(b"\x00" * 512)
    (ov_dir / "bookend_intro_4K.mp4").write_bytes(b"\x00" * 512)
    (ov_dir / "bookend_outro_4K.mp4").write_bytes(b"\x00" * 512)
    (proj_dir / "voiceover_en_c1_paced.wav").write_bytes(b"\x00" * 512)

    # Legacy 4.5s outro cut upgrades to 5.5s default when bookends.enabled is True without explicit short outro_dur_s
    cuts_in = [
        {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5},
        {"cut_num": 2, "source": "clip1.mp4", "is_still": False, "src_in": 2.0, "dur": 12.0},
        {"cut_num": 3, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 4.5},
    ]
    cuts = attach_bookend_cuts_if_needed(cuts_in, {"enabled": True}, overlays_dir=ov_dir, raw_dir=raw_dir)
    assert cuts[-1]["dur"] == pytest.approx(5.5)
    total_v1_s = sum(c["dur"] for c in cuts)  # 3.5 + 12.0 + 5.5 = 21.0s

    # Intentionally pass overflowing bgm_tracks (end_s=28.0 > 21.0s) and overflowing VO cue
    bgm_tracks_overflow = [
        {"file": str(raw_dir / "bgm1.mp3"), "start_s": 0.0, "end_s": 10.0},
        {"file": str(raw_dir / "bgm2.mp3"), "start_s": 9.0, "end_s": 28.0},
    ]
    clamped_bt = clamp_bgm_tracks_to_duration(bgm_tracks_overflow, total_v1_s)
    assert clamped_bt is not None and clamped_bt[-1]["end_s"] == pytest.approx(total_v1_s)

    monkeypatch.setattr("agvs_core.config.resolve_bgm_track_path", lambda f, **_kw: Path(f))
    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=ov_dir,
        bgm_track=raw_dir / "bgm1.mp3",
        cuts_spec=cuts,
        expanded_overlays=[],
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[{"id": "c1", "start_s": 19.0}],
        bgm_tracks_spec=bgm_tracks_overflow,
        dimension_lookup=lambda _p, _s: (3840, 2160),
        duration_lookup=lambda p: 5.0 if "voiceover" in p.name else 60.0,
    )
    fcproj_p = proj_dir / "test_outro.fcproj"
    fcproj_p.write_text(json.dumps(doc), encoding="utf-8")
    polish_and_render_project(fcproj_p, allow_used_music=True, run_essential_sound=False)

    polished = json.loads(fcproj_p.read_text(encoding="utf-8"))
    seq = polished["project"]["items"][str(polished["view"]["active_sequence"])]["kind"]["Sequence"]
    v1_ticks, max_audio_ticks = clamp_and_assert_audio_tracks_to_v1(seq)
    assert v1_ticks == max_audio_ticks
    assert v1_ticks == int(round(total_v1_s * 30)) * (TICKS_PER_SEC // 30)

    # Verify closing dip_to_black on bookend_outro is <= 0.8s and 100% legible hold is >= 4.5s
    v1_items = seq["video_tracks"][0]["items"]
    outro_item = v1_items[-1]
    dip_tr = seq["video_tracks"][0]["transitions"][-1]
    assert dip_tr["effect"]["effect"] == "dip_to_black"
    dip_dur_s = dip_tr["duration"] / TICKS_PER_SEC
    outro_dur_s = outro_item["duration"] / TICKS_PER_SEC
    readable_hold_s = outro_dur_s - dip_dur_s
    assert dip_dur_s <= MAX_OUTRO_DIP_TO_BLACK_S + 1e-3
    assert readable_hold_s >= MIN_OUTRO_READABLE_HOLD_S


def test_final_speech_cut_silence_valley_guard_extends_and_trims_cleanly() -> None:
    # Case A: Cut ends mid-word inside ongoing sentence -> raises when auto_heal=False, extends when auto_heal=True
    words_a = {
        "VIDEO_36.MP4": [
            (22.10, 22.80, "just"),
            (22.82, 23.40, "like"),
            (23.45, 24.95, "Mallorca"),
        ]
    }
    cuts_a = [
        {"cut_num": 1, "source": "VIDEO_36.MP4", "is_still": False, "src_in": 1.2, "dur": 23.2},  # src_out = 24.40s (mid-word!)
        {"cut_num": 2, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5},
    ]
    bds_a = [{"cut_num": 1, "source": "VIDEO_36.MP4", "src_in": 1.2, "dur": 23.2, "stem_file": "dlg1.wav"}]

    with pytest.raises(MidWordCutChopError):
        ensure_final_speech_cut_silence_valley(cuts_a, bds_a, word_timestamps_by_file=words_a, auto_heal=False)

    res_ext = ensure_final_speech_cut_silence_valley(cuts_a, bds_a, word_timestamps_by_file=words_a, auto_heal=True)
    assert res_ext["healed"] is True
    new_src_out_a = 1.2 + cuts_a[0]["dur"]
    assert new_src_out_a >= 24.95 + 0.50  # >= 0.50s post-syllable silence hold!
    assert bds_a[0]["dur"] == cuts_a[0]["dur"]

    # Strict re-verification after healing passes with 0 changes
    res_ext_verify = ensure_final_speech_cut_silence_valley(cuts_a, bds_a, word_timestamps_by_file=words_a, auto_heal=False)
    assert res_ext_verify["healed"] is False

    # Case B: Main sentence ends at 25.00s, clean 0.80s silence valley [25.00..25.80s], stray new remark chopped at 26.20s
    words_b = {
        "VIDEO_36.MP4": [
            (23.45, 25.00, "Mallorca"),
            (25.80, 26.80, "Наблюдательное"),
        ]
    }
    cuts_b = [
        {"cut_num": 1, "source": "VIDEO_36.MP4", "is_still": False, "src_in": 1.2, "dur": 25.0},  # src_out = 26.20s
        {"cut_num": 2, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 5.5},
    ]
    bds_b = [{"cut_num": 1, "source": "VIDEO_36.MP4", "src_in": 1.2, "dur": 25.0, "stem_file": "dlg1.wav"}]
    ovs_b = [{"kind": "translation_subtitle", "file": "sub36.png", "start_s": 0.5, "dur_s": 24.5, "track": "V3"}]

    res_trim = ensure_final_speech_cut_silence_valley(
        cuts_b, bds_b, overlays_spec=ovs_b, word_timestamps_by_file=words_b, auto_heal=True
    )
    assert res_trim["healed"] is True
    new_src_out_b = 1.2 + cuts_b[0]["dur"]
    assert 25.50 <= new_src_out_b <= 25.72  # Inside silence valley with >= 0.50s post-syllable hold before 25.80s!
    assert ovs_b[0]["start_s"] + ovs_b[0]["dur_s"] <= cuts_b[0]["dur"]
    ensure_final_speech_cut_silence_valley(cuts_b, bds_b, word_timestamps_by_file=words_b, auto_heal=False)


def test_a1_lcut_overhang_not_cancelled_by_ambient_road_noise_and_has_035s_crossfade(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    ov_dir = tmp_path / "ov"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, ov_dir, proj_dir):
        d.mkdir()
    for fn in ("talk1.mp4", "road_broll.mp4", "talk3.mp4", "bgm.mp3"):
        (raw_dir / fn).write_bytes(b"\x00" * 256)
    (proj_dir / "dlg1.wav").write_bytes(b"\x00" * 256)
    (proj_dir / "dlg3.wav").write_bytes(b"\x00" * 256)

    # Cut 1 (dur=4.5s) has boosted dialogue needing 6.2s (+1.7s L-cut overhang).
    # Cut 2 (dur=5.0s) is outdoor road B-roll with ambient `a1_gain: -14.0` (> -35.0) and NO boosted dialogue.
    # Cut 3 (dur=4.0s) has boosted dialogue starting at 9.5s.
    cuts = [
        {"cut_num": 1, "source": "talk1.mp4", "is_still": False, "src_in": 0.0, "dur": 4.5, "a1_gain": -60.0},
        {"cut_num": 2, "source": "road_broll.mp4", "is_still": False, "src_in": 5.0, "dur": 5.0, "a1_gain": -14.0},
        {"cut_num": 3, "source": "talk3.mp4", "is_still": False, "src_in": 0.0, "dur": 4.0, "a1_gain": -60.0},
    ]
    boosted_dialogs = [
        {"cut_num": 1, "source": "talk1.mp4", "src_in": 0.0, "dur": 4.5, "_effective_stem_dur": 6.2, "stem_file": "dlg1.wav"},
        {"cut_num": 3, "source": "talk3.mp4", "src_in": 0.0, "dur": 4.0, "_effective_stem_dur": 4.0, "stem_file": "dlg3.wav"},
    ]

    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=ov_dir,
        bgm_track=raw_dir / "bgm.mp3",
        cuts_spec=cuts,
        expanded_overlays=[],
        boosted_dialogs=boosted_dialogs,
        sfx_cues=[],
        vo_cues=[],
        dimension_lookup=lambda _p, _s: (3840, 2160),
        duration_lookup=lambda _p: 30.0,
    )
    seq = doc["project"]["items"][str(doc["view"]["active_sequence"])]["kind"]["Sequence"]
    a1_track = seq["audio_tracks"][0]
    a1_items = a1_track["items"]
    assert len(a1_items) == 3

    # Cut 1 dialogue stem MUST NOT be cancelled at 4.5s by Cut 2's -14 dB ambient road noise: plays full 6.2s!
    assert a1_items[0]["duration"] / TICKS_PER_SEC == pytest.approx(6.2, abs=0.04)
    assert a1_items[1]["start"] / TICKS_PER_SEC == pytest.approx(6.2, abs=0.04)
    assert a1_items[1]["duration"] / TICKS_PER_SEC == pytest.approx(3.3, abs=0.04)

    # Smooth ~0.35s constant_power J/L crossfades exist at A1 boundaries
    a1_trs = a1_track["transitions"]
    assert len(a1_trs) == 2
    for tr in a1_trs:
        assert tr["effect"]["effect"] == "constant_power"
        assert tr["duration"] / TICKS_PER_SEC == pytest.approx(A1_BOUNDARY_FADE_S, abs=0.04)


def test_vo_telemetry_peak_sync_detects_digits_and_spelled_words_and_auto_aligns() -> None:
    # 1. Digit + spelled-out EN & RU speed/wattage extraction (ignoring pure distance "twenty miles")
    m_en = extract_cited_telemetry_metrics(
        "Surging past twenty-nine miles an hour and four hundred fifty watts, I flew under their wing shadows."
    )
    assert m_en["speed_mph"] == pytest.approx(29.0)
    assert m_en["power_w"] == pytest.approx(450.0)

    m_ru = extract_cited_telemetry_metrics(
        "Разогнавшись до сорока семи километров в час и четырёхсот пятидесяти ватт, я пронёсся под крыльями."
    )
    assert m_ru["speed_kmh"] == pytest.approx(47.0)
    assert m_ru["speed_mph"] == pytest.approx(29.2, abs=0.1)
    assert m_ru["power_w"] == pytest.approx(450.0)

    assert extract_cited_telemetry_metrics("Past Forever Marilyn, the loop rolled toward twenty miles.") == {}

    # 2. VO peak lag > 3.0s fails strict check and auto-aligns cleanly within <= 3.0s
    cuts = [
        {"cut_num": 1, "source": "c1.mp4", "dur": 112.5, "telemetry_samples": [{"tl_s": 50.0, "speed_mph": 19.0, "power_w": 180}]},
        {"cut_num": 2, "source": "c2.mp4", "dur": 12.8, "telemetry_samples": [{"tl_s": 120.0, "speed_mph": 26.5, "power_w": 390}]},
        {
            "cut_num": 3,
            "source": "c3_hero_sprint.mp4",
            "dur": 8.0,
            "telemetry_samples": [
                {"tl_s": 129.0, "speed_mph": 28.9, "power_w": 455},
                {"tl_s": 130.5, "speed_mph": 29.2, "power_w": 463},
                {"tl_s": 132.5, "speed_mph": 29.1, "power_w": 440},
            ],
        },
        {"cut_num": 4, "source": "c4.mp4", "dur": 21.9, "telemetry_samples": [{"tl_s": 140.0, "speed_mph": 27.0, "power_w": 230}]},
    ]
    vo_cues = [
        {"id": "cue_r2", "start_s": 113.0, "dur_s": 8.6},
        {"id": "cue_r3", "start_s": 139.0, "dur_s": 11.5},
    ]
    scripts = {
        "en": {
            "cue_r2": "Six ravens were gliding in formation down the levee.",
            "cue_r3": "Surging past 29.2 mph and 450 watts, I flew right underneath their wing shadows!",
        }
    }

    with pytest.raises(VOTelemetryPeakSyncError):
        verify_and_align_vo_telemetry_peaks(vo_cues, cuts, narration_scripts=scripts, auto_align_vo_peaks=False)

    aligned = verify_and_align_vo_telemetry_peaks(vo_cues, cuts, narration_scripts=scripts, auto_align_vo_peaks=True)
    assert len(aligned) == 1 and aligned[0]["aligned"] is True
    assert abs(vo_cues[1]["start_s"] - aligned[0]["peak_tl_s"]) <= 3.0
    assert vo_cues[1]["start_s"] >= 113.0 + 8.6 + 0.7  # Preserves >= 0.7s breathing margin after cue_r2!

    # Post-alignment hard validation succeeds
    verify_and_align_vo_telemetry_peaks(vo_cues, cuts, narration_scripts=scripts, auto_align_vo_peaks=False)


def test_cross_worker_hooks_bgm_merge_gap_foreign_v3_and_qa_loop_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. A2 ducking keyframes merge 1.8s breathing pause (< 2.5s BGM_SPEECH_MERGE_GAP_S) into ONE smooth plateau
    effs = make_bgm_ducking_effects(0.0, 20.0, [(3.0, 7.0), (8.8, 13.0)], duck_db=11.5)
    kfs = effs[0]["params"]["level"]["keyframes"]
    plateau_vals = [kf["value"]["Float"] for kf in kfs if 2.95 <= (kf["time"] / TICKS_PER_SEC) <= 13.05]
    assert len(plateau_vals) == 2 and all(v == pytest.approx(-11.5, abs=0.05) for v in plateau_vals)
    # Zero un-ducking keyframes inside the 7.0..8.8s breathing pause
    assert not any(3.05 < (kf["time"] / TICKS_PER_SEC) < 12.95 for kf in kfs)

    # 2. Wire build_project_timeline(--qa-loop) + ensure_foreign_speech_v3_cards + assert_foreign_speech_v3_coverage
    year_dir = tmp_path / "04_Project_Catalog" / "2026"
    proj_dir = year_dir / "2026-12-14_Test_Wiring"
    hot_dir = tmp_path / "Movies" / "2026" / "2026-12-14_Test_Wiring"
    proj_dir.mkdir(parents=True)
    hot_dir.mkdir(parents=True)
    (hot_dir / "clip1.mp4").write_bytes(b"\x00" * 512)
    bgm_p = tmp_path / "bgm.mp3"
    bgm_p.write_bytes(b"\x00" * 512)

    spec = {
        "project_name": "2026-12-14_Test_Wiring",
        "primary_language": "en",
        "bgm_track": "01_Rolling_Cadence/test_bgm.mp3",
        "hud_mode": "off",
        "bookends": {"enabled": False},
        "cuts": [{"cut_num": 1, "source": "clip1.mp4", "is_still": False, "src_in": 0.0, "dur": 6.0, "a1_gain": -60.0}],
        "overlays": [],
        "boosted_dialogs": [],
        "sfx_cues": [],
        "vo_cues": [],
        "live_subtitles": [],
    }
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")

    call_order: list[str] = []

    monkeypatch.setattr(tb, "get_studio_root", lambda: tmp_path)
    monkeypatch.setattr(tb, "get_hot_media_dir", lambda: tmp_path / "Movies")
    monkeypatch.setattr(tb, "get_exports_dir", lambda: tmp_path / "Exports")
    monkeypatch.setattr(tb, "get_cache_dir", lambda: tmp_path / "Cache")
    monkeypatch.setattr("agvs_core.config.resolve_bgm_track_path", lambda _r, **_kw: bgm_p)
    monkeypatch.setattr(tb, "probe_media_dimensions", lambda _p, _s: (3840, 2160))
    monkeypatch.setattr(tb, "get_audio_duration", lambda _p: 30.0)
    monkeypatch.setattr(tb, "render_declarative_overlays", lambda ovs, *_a, **_kw: {"en": list(ovs), "ru": list(ovs)})
    monkeypatch.setattr(tb, "prepare_paced_voiceovers", lambda *_a, **_kw: {})
    monkeypatch.setattr(tb, "prepare_boosted_dialog_stems", lambda *_a, **_kw: None)
    monkeypatch.setattr(tb, "build_broadcast_audio_mixes", lambda *_a, **_kw: -10.0)
    monkeypatch.setattr(tb, "polish_and_render_project", lambda p, **_kw: (call_order.append(f"polish:{p.name}"), p)[1])
    monkeypatch.setattr(tb, "render_headless_qa_proof_frames", lambda *_a, **_kw: [])

    def _fake_ensure_v3(ovs: list[dict[str, Any]], *_a: Any, **kw: Any) -> list[dict[str, Any]]:
        call_order.append(f"ensure_v3:{kw.get('edition')}")
        return ovs

    def _fake_assert_v3(ovs: list[dict[str, Any]], *_a: Any, **kw: Any) -> list[dict[str, Any]]:
        call_order.append(f"assert_v3:{kw.get('edition')}")
        return ovs

    monkeypatch.setattr(tb._vintage_cards_mod, "ensure_foreign_speech_v3_cards", _fake_ensure_v3, raising=False)
    monkeypatch.setattr(tb._vintage_cards_mod, "assert_foreign_speech_v3_coverage", _fake_assert_v3, raising=False)

    fake_qa_mod = types.ModuleType("agvs_core.qa_critic")
    fake_report = {"passed": True, "p0_count": 0, "p1_count": 0}

    def _fake_run_qa(p_dir: Path, max_iterations: int = 3, **kw: Any) -> Any:
        call_order.append(f"qa_loop:{Path(p_dir).name}:iter={max_iterations}")
        return fake_report

    fake_qa_mod.run_autonomous_timeline_qa = _fake_run_qa  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "agvs_core.qa_critic", fake_qa_mod)

    res = tb.build_project_timeline(proj_dir, allow_used_music=True, open_gui=False, run_qa_loop=True, qa_max_iterations=3)
    assert res["qa_report"] == fake_report
    assert "ensure_v3:en" in call_order
    assert "assert_v3:en" in call_order
    assert "qa_loop:2026-12-14_Test_Wiring:iter=3" in call_order
    assert call_order.index("polish:2026-12-14_Test_Wiring.fcproj") < call_order.index(
        "qa_loop:2026-12-14_Test_Wiring:iter=3"
    )

    # CLI `--qa-loop` flag routes cleanly through main()
    call_order.clear()
    rc = tb.main(["--project-dir", str(proj_dir), "--allow-used-music", "--no-open-gui", "--qa-loop", "--qa-max-iterations", "2"])
    assert rc == 0
    assert "qa_loop:2026-12-14_Test_Wiring:iter=2" in call_order
