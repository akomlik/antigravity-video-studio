"""Unit tests for Stage 0 Visual Landmark GPX Ground-Truth Anchoring (`agvs_core.ingest_sync`)."""

import datetime as dt
import pytest

from agvs_core.ingest_sync import parse_gpx_anchor_spec, verify_visual_gpx_anchors


def test_parse_gpx_anchor_spec_full_and_default_sec() -> None:
    anc = parse_gpx_anchor_spec(
        "VIDEO_1794650706649.MP4@0.0=39.750113,3.163671:70kmh sign before Torrent de Son Baulo bridge"
    )
    assert anc["clip"] == "VIDEO_1794650706649.MP4"
    assert anc["clip_offset_s"] == 0.0
    assert anc["lat"] == pytest.approx(39.750113)
    assert anc["lon"] == pytest.approx(3.163671)
    assert "Son Baulo" in anc["label"]

    anc2 = parse_gpx_anchor_spec("VIDEO_1794661264921.MP4=39.814601,3.103533")
    assert anc2["clip_offset_s"] == 0.0
    assert anc2["label"] == ""


def test_verify_visual_gpx_anchors_locks_src_in_and_detects_drift() -> None:
    t0 = dt.datetime(2026, 11, 14, 10, 5, 6, tzinfo=dt.timezone.utc)
    gpx_points = [
        {"time": t0, "lat": 39.749700, "lon": 3.163400, "dist_km": 22.85},
        {"time": t0 + dt.timedelta(seconds=5), "lat": 39.750113, "lon": 3.163671, "dist_km": 22.90},
    ]
    media_items = [
        {
            "filename": "VIDEO_1794650706649.MP4",
            "creation_time_utc": "2026-11-14T10:05:06Z",
            "editorial": {"recommended_in_s": 0.5, "recommended_out_s": 4.5},
        },
        {
            "filename": "VIDEO_DRIFTED.MP4",
            "creation_time_utc": "2026-11-14T10:03:06Z",
            "editorial": {"recommended_in_s": 0.5, "recommended_out_s": 4.5},
        },
    ]

    verified = verify_visual_gpx_anchors(
        media_items,
        gpx_points,
        [
            parse_gpx_anchor_spec("VIDEO_1794650706649.MP4@0.0=39.750113,3.163671:Son Baulo 70 sign"),
            parse_gpx_anchor_spec("VIDEO_DRIFTED.MP4@0.0=39.750113,3.163671:Drifted test"),
        ],
    )
    assert len(verified) == 2
    assert verified[0]["status"] == "verified_locked"
    assert verified[0]["residual_clock_drift_s"] == 0.0
    assert media_items[0]["editorial"]["recommended_in_s"] == 0.0
    assert media_items[0]["editorial"]["visual_anchor_locked"] is True

    assert verified[1]["status"] == "clock_drift_detected"
    assert verified[1]["residual_clock_drift_s"] > 100.0


def test_detect_multi_camera_overlaps_and_offsets() -> None:
    from agvs_core.ingest_sync import detect_multi_camera_overlaps

    items = [
        {
            "filename": "DJI_20261203133653_0011_D.MP4",
            "media_type": "video",
            "source_device": "DJI_Osmo_Action_5_Pro",
            "creation_time_utc": "2026-12-03T21:36:53Z",
            "duration_s": 95.77,
        },
        {
            "filename": "VIDEO_1796333818175.MP4",
            "media_type": "video",
            "source_device": "BleeqUP_Ranger_AI",
            "creation_time_utc": "2026-12-03T21:36:58Z",
            "duration_s": 67.23,
        },
        {
            "filename": "DJI_20261203133921_0012_D.MP4",
            "media_type": "video",
            "source_device": "DJI_Osmo_Action_5_Pro",
            "creation_time_utc": "2026-12-03T21:39:22Z",
            "duration_s": 14.93,
        },
    ]
    overlaps = detect_multi_camera_overlaps(items)
    assert len(overlaps) == 1
    assert overlaps[0]["clip_a"] == "DJI_20261203133653_0011_D.MP4"
    assert overlaps[0]["clip_b"] == "VIDEO_1796333818175.MP4"
    assert overlaps[0]["overlap_s"] == pytest.approx(67.23)
    assert overlaps[0]["offset_b_minus_a_s"] == pytest.approx(5.0)


def test_companion_wav_backup_schema_relative_path_guard() -> None:
    from agvs_core.schemas.manifest import MediaInventoryItem, SecuritySchemaError

    ok = MediaInventoryItem(
        filename="DJI_20261203114416_0006_D.MP4",
        media_type="video",
        source_device="DJI_Osmo_Action_5_Pro",
        companion_wav_backup="DJI_20261203114416_0006_D.WAV",
        video_bitrate_mbps=91.7,
    )
    assert ok.companion_wav_backup == "DJI_20261203114416_0006_D.WAV"

    with pytest.raises(SecuritySchemaError):
        MediaInventoryItem(
            filename="DJI_20261203114416_0006_D.MP4",
            media_type="video",
            companion_wav_backup="/Users/testuser/Movies/DJI_0006_D.WAV",
        )

