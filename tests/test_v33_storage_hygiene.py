"""Unit tests for AGVS v3.3 Zero-Bloat Storage Hygiene, 3-Stage Media Lifecycle & Event-Grouped Lightroom Import."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from agvs_core.config import (
    get_project_build_scratch_dir,
    get_project_overlays_dir,
    is_catalog_project_dir,
    resolve_project_scratch_file,
)
from agvs_core.storage_hygiene import (
    archive_published_4k_masters,
    audit_studio_storage_hygiene,
    evacuate_catalog_transient_files,
    find_heic_or_raw_duplicate_jpegs,
    import_project_keeper_stills_to_lightroom,
    load_lightroom_imported_stills_ledger,
    purge_published_raw_video,
    resolve_cataloged_movie_still_photo_ids,
    resolve_lightroom_event_folder,
    stage_a_purge_published_transients,
    stage_b_tier_hot_to_cold_ssd,
    stage_c_sunset_cold_raw_video,
)


def _create_mock_studio(tmp_path: Path) -> dict[str, Path]:
    studio_root = tmp_path / "studio"
    (studio_root / "04_Project_Catalog" / "2026").mkdir(parents=True)
    (studio_root / "00_Archive_Indexes").mkdir(parents=True)
    (studio_root / "studio.conf").write_text(
        json.dumps({"studio_name": "Test Studio", "version": "3.3.0"}),
        encoding="utf-8",
    )
    hot_root = tmp_path / "hot_movies"
    cold_root = tmp_path / "cold_crucial" / "Movies"
    cache_dir = tmp_path / "cache_previews"
    scratch_root = cache_dir / "build"
    exports_root = tmp_path / "exports"
    pictures_root = tmp_path / "Pictures"
    for d in (hot_root, cache_dir, scratch_root, exports_root, pictures_root):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "studio_root": studio_root,
        "hot_root": hot_root,
        "cold_root": cold_root,
        "cache_dir": cache_dir,
        "scratch_root": scratch_root,
        "exports_root": exports_root,
        "pictures_root": pictures_root,
    }


def test_catalog_scratch_routing_vs_non_catalog_backcompat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _create_mock_studio(tmp_path)
    monkeypatch.setenv("AGVS_BUILD_SCRATCH_DIR", str(env["scratch_root"]))
    monkeypatch.delenv("AGVS_FORCE_SCRATCH_ROUTING", raising=False)

    # 1. Non-catalog `tmp_path` directory stays in-place for 100% test backward compatibility
    plain_tmp_proj = tmp_path / "synthetic_unit_proj"
    plain_tmp_proj.mkdir()
    assert is_catalog_project_dir(plain_tmp_proj, studio_root=env["studio_root"]) is False
    assert get_project_build_scratch_dir(plain_tmp_proj, studio_root=env["studio_root"]) == plain_tmp_proj.resolve()

    # 2. Catalog project routes writes outside Google Drive to `scratch_root/2026/<project>/`
    cat_proj = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-12-14_Test_Ride"
    cat_proj.mkdir(parents=True)
    assert is_catalog_project_dir(cat_proj, studio_root=env["studio_root"]) is True

    # Legacy file inside `cat_proj` is still found on read before evacuation
    legacy_vo = cat_proj / "voiceover_en_c1_paced.wav"
    legacy_vo.write_bytes(b"LEGACY_VO")
    assert resolve_project_scratch_file(cat_proj, "voiceover_en_c1_paced.wav", studio_root=env["studio_root"]) == legacy_vo

    # New writes go strictly to external `scratch_root`, leaving `cat_proj` untouched
    new_master = resolve_project_scratch_file(
        cat_proj, "camera_audio_master.wav", for_write=True, studio_root=env["studio_root"]
    )
    new_master.write_bytes(b"SCRATCH_PCM")
    assert new_master == env["scratch_root"] / "2026" / "2026-12-14_Test_Ride" / "camera_audio_master.wav"
    assert not (cat_proj / "camera_audio_master.wav").exists()

    ov_dir = get_project_overlays_dir(cat_proj, create=True, studio_root=env["studio_root"])
    assert ov_dir == env["scratch_root"] / "2026" / "2026-12-14_Test_Ride" / "overlays"
    assert not (cat_proj / "overlays").exists()


def test_evacuate_catalog_transient_files_protects_active_moves_wip_purges_published(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    cat_year = env["studio_root"] / "04_Project_Catalog" / "2026"

    # Case 1: Active in-flight build (modified just now) -> skipped automatically!
    active_proj = cat_year / "2026-12-14_Active_Build"
    active_proj.mkdir()
    (active_proj / "Storyboard.md").write_text("# Active\n", encoding="utf-8")
    (active_proj / "camera_audio_master.wav").write_bytes(b"X" * 4096)
    res_active = evacuate_catalog_transient_files(
        active_proj,
        studio_root=env["studio_root"],
        scratch_root=env["scratch_root"],
        active_grace_minutes=45.0,
    )
    assert res_active["status"] == "skipped_active_build"
    assert (active_proj / "camera_audio_master.wav").exists()

    # Case 2: Unpublished WIP project (older than grace window) -> moved to scratch + `.fcproj` relinked!
    wip_proj = cat_year / "2026-12-10_WIP_Edit"
    (wip_proj / "overlays").mkdir(parents=True)
    (wip_proj / "Storyboard.md").write_text("# WIP\n", encoding="utf-8")
    (wip_proj / "timeline_spec.json").write_text("{}", encoding="utf-8")
    (wip_proj / "captions.en.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    (wip_proj / "thumbnail.jpg").write_bytes(b"JPG")
    (wip_proj / "full_audio_en.wav").write_bytes(b"W" * 8192)
    (wip_proj / "voiceover_en_cue1_paced.wav").write_bytes(b"V" * 2048)
    (wip_proj / "overlays" / "bookend_intro_4K.mp4").write_bytes(b"M" * 4096)
    fcproj_p = wip_proj / "2026-12-10_WIP_Edit.fcproj"
    fcproj_p.write_text(
        json.dumps({
            "items": {
                "1": {"path": f"{wip_proj}/voiceover_en_cue1_paced.wav"},
                "2": {"path": f"{wip_proj}/overlays/bookend_intro_4K.mp4"},
            }
        }),
        encoding="utf-8",
    )
    old_ts = time.time() - 7200.0
    for p in [wip_proj, *wip_proj.rglob("*")]:
        os.utime(p, (old_ts, old_ts))

    res_wip = evacuate_catalog_transient_files(
        wip_proj,
        studio_root=env["studio_root"],
        scratch_root=env["scratch_root"],
        active_grace_minutes=45.0,
        now_epoch=time.time(),
    )
    assert res_wip["status"] == "evacuated"
    assert res_wip["mode"] == "move_to_scratch"
    dest_scratch = env["scratch_root"] / "2026" / wip_proj.name
    assert not (wip_proj / "full_audio_en.wav").exists()
    assert not (wip_proj / "overlays").exists()
    assert (dest_scratch / "full_audio_en.wav").exists()
    assert (dest_scratch / "overlays" / "bookend_intro_4K.mp4").exists()
    # Permanent `< 2 MB` recipe preserved untouched
    for keep_name in ("Storyboard.md", "timeline_spec.json", "captions.en.srt", "thumbnail.jpg", fcproj_p.name):
        assert (wip_proj / keep_name).exists()
    # `.fcproj` rewritten cleanly to point at `dest_scratch`
    relinked_fc = fcproj_p.read_text(encoding="utf-8")
    assert f"{dest_scratch}/voiceover_en_cue1_paced.wav" in relinked_fc
    assert f"{dest_scratch}/overlays/bookend_intro_4K.mp4" in relinked_fc

    # Case 3a: Recent / active-trip verified published project -> evacuated from GDrive to scratch + `.fcproj` relinked for offline FilmCraft playback!
    pub_proj = cat_year / "2026-12-05_Published_Ride"
    (pub_proj / "overlays").mkdir(parents=True)
    (pub_proj / "Storyboard.md").write_text("flickr_publishing: skip\n", encoding="utf-8")
    (pub_proj / "youtube_metadata.json").write_text(
        json.dumps({"published_video_id": "abc123xyz"}), encoding="utf-8"
    )
    (pub_proj / "bgm_bed_master.wav").write_bytes(b"B" * 8192)
    (pub_proj / "overlays" / "hud_001.png").write_bytes(b"P" * 1024)
    pub_fc = pub_proj / "2026-12-05_Published_Ride.fcproj"
    pub_fc.write_text(json.dumps({"items": {"1": {"path": f"{pub_proj}/overlays/hud_001.png"}}}), encoding="utf-8")

    res_pub_recent = evacuate_catalog_transient_files(
        pub_proj,
        studio_root=env["studio_root"],
        scratch_root=env["scratch_root"],
        include_recent=True,
        today=dt.date(2026, 12, 16),
    )
    assert res_pub_recent["mode"] == "move_to_scratch"
    assert not (pub_proj / "bgm_bed_master.wav").exists()
    assert not (pub_proj / "overlays").exists()
    pub_scratch = env["scratch_root"] / "2026" / pub_proj.name
    assert (pub_scratch / "bgm_bed_master.wav").exists()
    assert (pub_scratch / "overlays" / "hud_001.png").exists()
    assert f"{pub_scratch}/overlays/hud_001.png" in pub_fc.read_text(encoding="utf-8")
    assert (pub_proj / "Storyboard.md").exists()
    assert (pub_proj / "youtube_metadata.json").exists()

    # Case 3b: Aged prior-event published project (>= 14d & outside active event) -> transient bloat deleted directly
    old_pub = cat_year / "2026-10-15_Old_Mallorca_Ride"
    (old_pub / "overlays").mkdir(parents=True)
    (old_pub / "Storyboard.md").write_text("flickr_publishing: skip\n", encoding="utf-8")
    (old_pub / "youtube_metadata.json").write_text(
        json.dumps({"published_video_id": "old999xyz"}), encoding="utf-8"
    )
    (old_pub / "bgm_bed_master.wav").write_bytes(b"B" * 4096)
    res_pub_old = evacuate_catalog_transient_files(
        old_pub,
        studio_root=env["studio_root"],
        scratch_root=env["scratch_root"],
        include_recent=True,
        today=dt.date(2026, 12, 16),
    )
    assert res_pub_old["mode"] == "purge_published"
    assert not (old_pub / "bgm_bed_master.wav").exists()
    assert not (env["scratch_root"] / "2026" / old_pub.name).exists()


def test_stage_a_purge_published_transients_preserves_standalone_jpg_and_protects_unpublished(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    proj_name = "2026-12-08_PS_Ride"
    cat_dir = env["studio_root"] / "04_Project_Catalog" / "2026" / proj_name
    raw_dir = env["hot_root"] / "2026" / proj_name
    exp_dir = env["exports_root"] / "2026"
    scratch_proj = env["scratch_root"] / "2026" / proj_name
    for d in (cat_dir / "overlays", raw_dir / ".proxies", raw_dir / ".flashback_candidates", exp_dir, scratch_proj):
        d.mkdir(parents=True, exist_ok=True)

    # Raw camera originals + transient proxy/HEIC-dup files
    (raw_dir / "DJI_001.MP4").write_bytes(b"VIDEO_RAW")
    (raw_dir / "IMG_5001.HEIC").write_bytes(b"HEIC_ORIGINAL")
    (raw_dir / "IMG_5001.jpg").write_bytes(b"HEIC_CONVERTED_DUP")
    (raw_dir / "IMG_20261208_ROVER.JPG").write_bytes(b"STANDALONE_ROVER_JPG")
    (raw_dir / ".proxies" / "DJI_001_strip.jpg").write_bytes(b"PROXY")
    (raw_dir / ".flashback_candidates" / "cand1.jpg").write_bytes(b"FLASH")

    # Exports, QA proxy, scratch, and catalog files
    (exp_dir / f"{proj_name}.mp4").write_bytes(b"EXP_EN")
    (exp_dir / f"{proj_name}_RU.mp4").write_bytes(b"EXP_RU")
    (env["cache_dir"] / f"{proj_name}_qa_proxy.mp4").write_bytes(b"QA_PROXY")
    (scratch_proj / "full_audio_en.wav").write_bytes(b"SCRATCH_WAV")
    (cat_dir / "Storyboard.md").write_text("# Story\n", encoding="utf-8")
    (cat_dir / "timeline_spec.json").write_text("{}", encoding="utf-8")
    (cat_dir / "qa_audit_report.md").write_text("# QA Passed\n", encoding="utf-8")
    (cat_dir / "camera_audio_master.wav").write_bytes(b"CAT_WAV")

    # 1. Unpublished -> strictly protected!
    unpub_res = stage_a_purge_published_transients(
        cat_dir,
        raw_media_dir=raw_dir,
        exports_dir=exp_dir,
        cache_dir=env["cache_dir"],
        scratch_root=env["scratch_root"],
        studio_root=env["studio_root"],
    )
    assert unpub_res["status"] == "protected_unpublished"
    assert (exp_dir / f"{proj_name}.mp4").exists()
    assert (raw_dir / "IMG_5001.jpg").exists()

    # 2. Mark published on YouTube + Flickr -> Stage A purges all transients cleanly
    (cat_dir / "youtube_metadata.json").write_text(
        json.dumps({
            "published_youtube_url": "https://www.youtube.com/watch?v=ps123",
            "published_flickr_url": "https://www.flickr.com/photos/apkom/999",
        }),
        encoding="utf-8",
    )
    assert [p.name for p in find_heic_or_raw_duplicate_jpegs(raw_dir)] == ["IMG_5001.jpg"]

    # 2a. Recent / active-trip published film -> Stage A purges Exports/QA-proxy/.proxies/.HEIC-dups,
    # evacuates catalog transients to `scratch_proj`, and RETAINS `scratch_proj` for offline FilmCraft playback!
    pub_res = stage_a_purge_published_transients(
        cat_dir,
        raw_media_dir=raw_dir,
        exports_dir=exp_dir,
        cache_dir=env["cache_dir"],
        scratch_root=env["scratch_root"],
        studio_root=env["studio_root"],
        today=dt.date(2026, 12, 16),
    )
    assert pub_res["status"] == "purged"
    assert pub_res["scratch_retained_for_offline_playback"] is True
    assert not (exp_dir / f"{proj_name}.mp4").exists()
    assert not (exp_dir / f"{proj_name}_RU.mp4").exists()
    assert not (env["cache_dir"] / f"{proj_name}_qa_proxy.mp4").exists()
    assert not (cat_dir / "camera_audio_master.wav").exists()
    assert (scratch_proj / "full_audio_en.wav").exists()
    assert (scratch_proj / "camera_audio_master.wav").exists()
    assert not (raw_dir / ".proxies").exists()
    assert not (raw_dir / ".flashback_candidates").exists()
    assert not (raw_dir / "IMG_5001.jpg").exists()

    # 2b. Once aged past the 14-day window & outside the active event (or `purge_recent_scratch=True`), `scratch_proj` purges too
    aged_res = stage_a_purge_published_transients(
        cat_dir,
        raw_media_dir=raw_dir,
        exports_dir=exp_dir,
        cache_dir=env["cache_dir"],
        scratch_root=env["scratch_root"],
        studio_root=env["studio_root"],
        protect_latest_event=False,
        today=dt.date(2027, 1, 20),
    )
    assert aged_res["scratch_retained_for_offline_playback"] is False
    assert not scratch_proj.exists()

    # True camera originals & `< 2 MB` catalog recipe strictly preserved!
    assert (raw_dir / "DJI_001.MP4").exists()
    assert (raw_dir / "IMG_5001.HEIC").exists()
    assert (raw_dir / "IMG_20261208_ROVER.JPG").exists()
    assert (cat_dir / "Storyboard.md").exists()
    assert (cat_dir / "timeline_spec.json").exists()
    assert (cat_dir / "qa_audit_report.md").exists()


def test_keeper_stills_import_event_trip_folder_including_mexico_leg_burst_and_calibration_filter(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    trip_rules = [
        {
            "folder": "2026/2026-12-Palm_Springs",
            "start_date": "2026-11-28",
            "end_date": "2027-01-15",
            "keywords": ["California|Palm Springs"],
        }
    ]

    # 1. Verify Event/Trip folder resolution:
    # - Palm Springs ride (Dec 12) AND Mexico Dental leg (Dec 15) BOTH land in `2026/2026-12-Palm_Springs`!
    ps_cat = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-12-12_Nina_CV_Link"
    mx_cat = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-12-15_Mexico_Dental_Day"
    sj_cat = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-07-18_Hamilton_Ride"
    for d in (ps_cat, mx_cat, sj_cat):
        d.mkdir(parents=True)

    ps_dest, _ = resolve_lightroom_event_folder(
        ps_cat, dt.date(2026, 12, 12), pictures_root=env["pictures_root"], trip_rules=trip_rules
    )
    mx_dest, _ = resolve_lightroom_event_folder(
        mx_cat, dt.date(2026, 12, 15), pictures_root=env["pictures_root"], trip_rules=trip_rules
    )
    sj_dest, _ = resolve_lightroom_event_folder(
        sj_cat, dt.date(2026, 7, 18), pictures_root=env["pictures_root"], trip_rules=trip_rules
    )
    assert ps_dest == env["pictures_root"] / "2026" / "2026-12-Palm_Springs"
    assert mx_dest == env["pictures_root"] / "2026" / "2026-12-Palm_Springs"
    # Standalone summer ride gets named event folder, NEVER bare `2026-07-18`!
    assert sj_dest == env["pictures_root"] / "2026" / "2026-07-18_Hamilton_Ride"

    # 2. Test full keeper discovery + GPX interpolation + Mexico keyword tagging + `.lrcat` dedup
    mx_raw = env["hot_root"] / "2026" / mx_cat.name
    mx_raw.mkdir(parents=True)
    (mx_cat / "Storyboard.md").write_text("Featured hero shot: IMG_9802.HEIC in Algodones Mexico.\n", encoding="utf-8")

    # GPX track for coordinate interpolation on non-geotagged Rover JPG
    (mx_raw / "walk.gpx").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1"><trk><trkseg>
  <trkpt lat="32.7150" lon="-114.7300"><ele>43.0</ele><time>2026-12-15T18:00:00Z</time></trkpt>
  <trkpt lat="32.7160" lon="-114.7320"><ele>44.0</ele><time>2026-12-15T18:10:00Z</time></trkpt>
</trkseg></trk></gpx>""",
        encoding="utf-8",
    )

    # Populate stills:
    # - IMG_9800.HEIC: Garmin bigclock calibration shot -> MUST SKIP
    # - IMG_9801.HEIC + IMG_9801.jpg + IMG_9802.HEIC: 1.0s burst where IMG_9802.HEIC is featured in Storyboard -> KEEP IMG_9802.HEIC only!
    # - IMG_9805.HEIC: already in `.lrcat` -> SKIP as `already_in_catalog`
    # - IMG_ROVER_01.JPG: standalone Rover JPEG at 18:05:00Z -> KEEP & interpolate GPX `(32.7155, -114.7310)`!
    (mx_raw / "IMG_9800.HEIC").write_bytes(b"CAL" * 200)
    (mx_raw / "IMG_9801.HEIC").write_bytes(b"BURST_BIGGER" * 500)
    (mx_raw / "IMG_9801.jpg").write_bytes(b"DUP_JPG" * 100)
    (mx_raw / "IMG_9802.HEIC").write_bytes(b"FEATURED_BURST" * 300)
    (mx_raw / "IMG_9803.HEIC").write_bytes(b"GPX_INTERP_HEIC" * 300)
    (mx_raw / "IMG_9805.HEIC").write_bytes(b"ALREADY_LR" * 300)
    (mx_raw / "IMG_1797283668831.JPG").write_bytes(b"ROVER_EPOCH_GARBAGE" * 400)
    (mx_raw / "IMG_ROVER_01.JPG").write_bytes(b"ROVER_ORIG" * 400)

    (mx_cat / "project_manifest.json").write_text(
        json.dumps({
            "media_inventory": [
                {
                    "filename": "IMG_9800.HEIC",
                    "creation_time_utc": "2026-12-15T17:55:00Z",
                    "editorial": {"calibration_clock_only": True},
                },
                {
                    "filename": "IMG_9801.HEIC",
                    "creation_time_utc": "2026-12-15T18:01:00Z",
                    "editorial": {"lat": 32.7151, "lon": -114.7302, "ele_m": 43.2},
                },
                {
                    "filename": "IMG_9802.HEIC",
                    "creation_time_utc": "2026-12-15T18:01:01Z",
                    "editorial": {"lat": 32.7151, "lon": -114.7302, "ele_m": 43.2},
                },
                {
                    "filename": "IMG_9803.HEIC",
                    "creation_time_utc": "2026-12-15T18:05:00Z",
                    "editorial": {},
                },
                {
                    "filename": "IMG_9805.HEIC",
                    "creation_time_utc": "2026-12-15T18:03:00Z",
                    "editorial": {"lat": 32.7153, "lon": -114.7305},
                },
                {
                    "filename": "IMG_ROVER_01.JPG",
                    "creation_time_utc": "2026-12-15T18:05:00Z",
                    "editorial": {},
                },
            ]
        }),
        encoding="utf-8",
    )

    # Create mock SQLite `.lrcat` containing `IMG_9805.HEIC`
    lrcat_p = tmp_path / "TestCatalog.lrcat"
    conn = sqlite3.connect(lrcat_p)
    conn.execute("CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, baseName TEXT, extension TEXT)")
    conn.execute("INSERT INTO AgLibraryFile (baseName, extension) VALUES ('IMG_9805', 'HEIC')")
    conn.commit()
    conn.close()

    mcp_calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_mcp(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        mcp_calls.append((tool_name, args))
        return {"success": True}

    imp_res = import_project_keeper_stills_to_lightroom(
        mx_cat,
        raw_media_dir=mx_raw,
        pictures_root=env["pictures_root"],
        trip_rules=trip_rules,
        lrcat_path=lrcat_p,
        mcp_caller=_fake_mcp,
    )
    assert imp_res["status"] == "imported"
    assert imp_res["dest_dir"] == str(env["pictures_root"] / "2026" / "2026-12-Palm_Springs")
    assert sorted(imp_res["imported_files"]) == ["IMG_1797283668831.JPG", "IMG_9802.HEIC", "IMG_9803.HEIC", "IMG_ROVER_01.JPG"]
    assert imp_res["already_in_catalog"] == ["IMG_9805.HEIC"]
    assert imp_res["skipped_rover"] == []
    assert imp_res["skipped_calibration"] == ["IMG_9800.HEIC"]
    assert imp_res["skipped_heic_dup_jpg"] == ["img_9801.jpg"]
    assert imp_res["skipped_bursts"] == ["IMG_9801.HEIC"]
    assert "California|Palm Springs" in imp_res["keywords_applied"]
    assert "Mexico" in imp_res["keywords_applied"]

    # Both `.HEIC` and BleeqUP Rover `.JPG` stills are copied into `~/Pictures/2026/2026-12-Palm_Springs/` for user review in LR!
    assert (mx_dest / "IMG_9802.HEIC").exists()
    assert (mx_dest / "IMG_9803.HEIC").exists()
    assert (mx_dest / "IMG_ROVER_01.JPG").exists()
    assert (mx_dest / "IMG_1797283668831.JPG").exists()

    # Single folder-level `import_photos` call (so LR `Previous Import` holds full batch), zero Develop presets applied
    import_calls = [args for name, args in mcp_calls if name == "import_photos"]
    assert import_calls == [{"source_path": str(mx_dest)}]
    assert imp_res["presets_applied"] is None

    # Staged into `AGVS / Last Import — To Review` & Storyboard hero `IMG_9802.HEIC` marked via Green Color Label + keyword (NOT Pick flag!)
    assert imp_res["review_collection"] == "AGVS / Last Import — To Review"
    assert imp_res["flagged_pick_files"] == []
    assert imp_res["movie_color_label"] == "green"
    assert imp_res["color_labeled_movie_files"] == ["IMG_9802.HEIC"]
    add_coll_calls = [args for name, args in mcp_calls if name == "add_to_collection"]
    assert len(add_coll_calls) == 1
    assert add_coll_calls[0]["collection_name"] == "AGVS / Last Import — To Review"
    assert len(add_coll_calls[0]["photo_ids"]) == 4
    flag_calls = [args for name, args in mcp_calls if name == "set_rating_and_flag"]
    assert flag_calls == []
    color_calls = [args for name, args in mcp_calls if name == "set_color_label"]
    assert color_calls == [{"photo_ids": [str(mx_dest / "IMG_9802.HEIC")], "label": "green"}]
    kw_calls = [args for name, args in mcp_calls if name == "set_keywords"]
    assert any(
        c.get("add_keywords") == [f"AGVS|Movies|{mx_cat.name}"] and c["photo_ids"] == [str(mx_dest / "IMG_9802.HEIC")]
        for c in kw_calls
    )

    # Verify GPX interpolation stamped onto un-geotagged `IMG_9803.HEIC` AND `IMG_ROVER_01.JPG` via `set_gps`
    gps_calls = [args for name, args in mcp_calls if name == "set_gps"]
    assert len(gps_calls) >= 3
    for fname in ("IMG_9803.HEIC", "IMG_ROVER_01.JPG"):
        interp_gps = next(c for c in gps_calls if c["photo_ids"][0].endswith(fname))
        assert interp_gps["latitude"] == pytest.approx(32.7155, abs=1e-3)
        assert interp_gps["longitude"] == pytest.approx(-114.7310, abs=1e-3)


def test_stage_b_hot_to_cold_tiering_and_stage_c_sunset_safety_gates(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    proj_name = "2025-10-01_Old_Mallorca_Climb"
    cat_dir = env["studio_root"] / "04_Project_Catalog" / "2025" / proj_name
    hot_proj = env["hot_root"] / "2025" / proj_name
    cat_dir.mkdir(parents=True)
    (hot_proj / ".proxies").mkdir(parents=True)

    (hot_proj / "DJI_CLIMB.MP4").write_bytes(b"4K_RAW_STREAM" * 1000)
    (hot_proj / "DJI_CLIMB_D.WAV").write_bytes(b"COMPANION_WAV" * 200)
    (hot_proj / "IMG_SUMMIT.HEIC").write_bytes(b"SUMMIT_HEIC" * 300)
    (hot_proj / "IMG_SUMMIT.jpg").write_bytes(b"DUP_JPG" * 100)
    (hot_proj / ".proxies" / "thumb.jpg").write_bytes(b"PROXY")

    (cat_dir / "Storyboard.md").write_text("# Mallorca Climb\nflickr_publishing: skip\n", encoding="utf-8")
    (cat_dir / "youtube_metadata.json").write_text(
        json.dumps({"published_youtube_url": "https://www.youtube.com/watch?v=mal2025"}),
        encoding="utf-8",
    )
    (cat_dir / f"{proj_name}.fcproj").write_text(
        json.dumps({"clip": f"{hot_proj}/DJI_CLIMB.MP4"}),
        encoding="utf-8",
    )
    (cat_dir / "project_manifest.json").write_text(
        json.dumps({"media_dir": str(hot_proj), "media_inventory": []}),
        encoding="utf-8",
    )

    # 1. Unmounted `/Volumes/NonExistentSSD/Movies` -> Stage B defers safely without data loss
    res_unmounted = stage_b_tier_hot_to_cold_ssd(
        cat_dir,
        today=dt.date(2026, 12, 15),
        hot_root=env["hot_root"],
        cold_root=Path("/Volumes/NonExistentCrucial99T/Movies"),
        studio_root=env["studio_root"],
    )
    assert res_unmounted["status"] == "deferred_cold_drive_unmounted"
    assert (hot_proj / "DJI_CLIMB.MP4").exists()

    # 2. Mounted cold root -> purges Stage A proxies/dup-JPG, tiers raw media, and creates ONE whole-folder symlink
    #    (`~/Movies/2025/<proj> -> /Volumes/Crucial-4T/Movies/2025/<proj>`) requiring ZERO `.fcproj` file-path rewrites!
    env["cold_root"].mkdir(parents=True, exist_ok=True)
    res_b = stage_b_tier_hot_to_cold_ssd(
        cat_dir,
        tier_after_days=45,
        today=dt.date(2026, 12, 15),
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        studio_root=env["studio_root"],
    )
    assert res_b["status"] == "tiered_to_cold_ssd"
    assert res_b["folder_symlink_created"] is True
    cold_proj = env["cold_root"] / "2025" / proj_name
    assert hot_proj.is_symlink()
    assert hot_proj.resolve() == cold_proj.resolve()
    assert (hot_proj / "DJI_CLIMB.MP4").exists()
    assert (cold_proj / "DJI_CLIMB.MP4").exists()
    assert (cold_proj / "IMG_SUMMIT.HEIC").exists()
    # Stage A prevented `.proxies/` and `.HEIC`-duplicate `.jpg` from bloating cold SSD!
    assert not (cold_proj / ".proxies").exists()
    assert not (cold_proj / "IMG_SUMMIT.jpg").exists()
    # `.fcproj` original `hot_proj` path resolves directly through the single folder symlink!
    fc_clip_path = Path(json.loads((cat_dir / f"{proj_name}.fcproj").read_text(encoding="utf-8"))["clip"])
    assert fc_clip_path.exists() and fc_clip_path.resolve() == (cold_proj / "DJI_CLIMB.MP4").resolve()

    # 3. Stage C (> 365 days): BLOCKED because `IMG_SUMMIT.HEIC` has not been imported into Lightroom yet!
    lrcat_empty = tmp_path / "Empty.lrcat"
    conn = sqlite3.connect(lrcat_empty)
    conn.execute("CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, baseName TEXT, extension TEXT)")
    conn.commit()
    conn.close()

    res_c_blocked = stage_c_sunset_cold_raw_video(
        cat_dir,
        sunset_after_days=365,
        today=dt.date(2026, 12, 15),
        cold_root=env["cold_root"],
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_sunset=True,
    )
    assert res_c_blocked["status"] == "blocked_unimported_keeper_stills"
    assert res_c_blocked["missing_keeper_stills"] == ["IMG_SUMMIT.HEIC"]
    assert (cold_proj / "DJI_CLIMB.MP4").exists()

    # 4. Import `IMG_SUMMIT.HEIC` -> verify `--confirm-sunset` gate -> then confirm Stage C sunset purge!
    (cat_dir / "lightroom_stills_imported.json").write_text(
        json.dumps({"imported_files": ["IMG_SUMMIT.HEIC"]}),
        encoding="utf-8",
    )
    res_c_needs_confirm = stage_c_sunset_cold_raw_video(
        cat_dir,
        sunset_after_days=365,
        today=dt.date(2026, 12, 15),
        cold_root=env["cold_root"],
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_sunset=False,
    )
    assert res_c_needs_confirm["status"] == "requires_confirm_sunset"
    assert (cold_proj / "DJI_CLIMB.MP4").exists()

    res_c_ok = stage_c_sunset_cold_raw_video(
        cat_dir,
        sunset_after_days=365,
        today=dt.date(2026, 12, 15),
        cold_root=env["cold_root"],
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_sunset=True,
    )
    assert res_c_ok["status"] == "sunset_purged"
    assert not (cold_proj / "DJI_CLIMB.MP4").exists()
    assert not (cold_proj / "DJI_CLIMB_D.WAV").exists()
    assert (cat_dir / "Storyboard.md").exists()

    # Studio hygiene audit reports 0 transient MB remaining
    audit = audit_studio_storage_hygiene(env["studio_root"], year="2025")
    assert audit["project_count"] == 1
    assert audit["total_gdrive_transient_mb"] == 0.0


def test_archive_4k_masters_and_magic_movie_purge_raw_with_milestone_protection(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    masters_root = tmp_path / "cold_crucial" / "Masters"
    masters_root.mkdir(parents=True)

    proj_name = "2026-11-10_Routine_Ride"
    cat_dir = env["studio_root"] / "04_Project_Catalog" / "2026" / proj_name
    raw_dir = env["hot_root"] / "2026" / proj_name
    exp_dir = env["exports_root"] / "2026"
    for d in (cat_dir, raw_dir, exp_dir):
        d.mkdir(parents=True)

    # Exports: 4K EN master, 4K RU master, plus transient 1080p Flickr transcode (1080p must NOT be archived!)
    (exp_dir / f"{proj_name}.mp4").write_bytes(b"4K_EN_MASTER" * 500)
    (exp_dir / f"{proj_name}_RU.mp4").write_bytes(b"4K_RU_MASTER" * 500)
    (exp_dir / f"{proj_name}_RU_1080p.mp4").write_bytes(b"1080P_FLICKR" * 200)
    (raw_dir / "DJI_RAW.MP4").write_bytes(b"RAW_ROLL" * 2000)
    (raw_dir / "IMG_KEEP.HEIC").write_bytes(b"KEEPER_HEIC" * 300)

    (cat_dir / "Storyboard.md").write_text("# Ride\n", encoding="utf-8")
    (cat_dir / "youtube_metadata.json").write_text(
        json.dumps({
            "published_youtube_url": "https://www.youtube.com/watch?v=r111",
            "published_flickr_url": "https://www.flickr.com/photos/apkom/111",
        }),
        encoding="utf-8",
    )

    # 1. Stage A copies 4K masters (excluding `_1080p`) to `Crucial-4T/Masters/2026/` before deleting `Exports/`
    res_a = stage_a_purge_published_transients(
        cat_dir,
        raw_media_dir=raw_dir,
        exports_dir=exp_dir,
        cold_masters_root=masters_root,
        cache_dir=env["cache_dir"],
        scratch_root=env["scratch_root"],
        studio_root=env["studio_root"],
    )
    assert res_a["status"] == "purged"
    assert res_a["master_archive"]["status"] == "archived"
    assert sorted(res_a["master_archive"]["archived_files"]) == [f"{proj_name}.mp4", f"{proj_name}_RU.mp4"]
    assert (masters_root / "2026" / f"{proj_name}.mp4").exists()
    assert (masters_root / "2026" / f"{proj_name}_RU.mp4").exists()
    assert not (masters_root / "2026" / f"{proj_name}_RU_1080p.mp4").exists()
    assert not (exp_dir / f"{proj_name}.mp4").exists()

    # 2. Magic-Movie raw purge blocks if keeper `.HEIC` is not yet in Lightroom!
    lrcat_empty = tmp_path / "Empty2.lrcat"
    conn = sqlite3.connect(lrcat_empty)
    conn.execute("CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, baseName TEXT, extension TEXT)")
    conn.commit()
    conn.close()

    res_blocked = purge_published_raw_video(
        cat_dir,
        grace_days=14,
        today=dt.date(2026, 12, 15),
        raw_media_dir=raw_dir,
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_purge=True,
    )
    assert res_blocked["status"] == "blocked_unimported_keeper_stills"
    assert (raw_dir / "DJI_RAW.MP4").exists()

    # 3. Special milestone flag (`preserve_raw_archive: true`, e.g. 40y graduation reunion) protects raw footage!
    (cat_dir / "lightroom_stills_imported.json").write_text(
        json.dumps({"imported_files": ["IMG_KEEP.HEIC"]}),
        encoding="utf-8",
    )
    (cat_dir / "Storyboard.md").write_text("# Reunion\npreserve_raw_archive: true\n", encoding="utf-8")
    res_milestone = purge_published_raw_video(
        cat_dir,
        grace_days=14,
        today=dt.date(2026, 12, 15),
        raw_media_dir=raw_dir,
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_purge=True,
    )
    assert res_milestone["status"] == "protected_special_milestone"
    assert (raw_dir / "DJI_RAW.MP4").exists()

    # 4. Routine ride (`preserve_raw_archive` absent) purges raw `.MP4` cleanly after 14d grace + `--confirm`!
    (cat_dir / "Storyboard.md").write_text("# Routine Ride\n", encoding="utf-8")
    res_purged = purge_published_raw_video(
        cat_dir,
        grace_days=14,
        today=dt.date(2026, 12, 15),
        raw_media_dir=raw_dir,
        lrcat_path=lrcat_empty,
        studio_root=env["studio_root"],
        confirm_purge=True,
    )
    assert res_purged["status"] == "raw_video_purged"
    assert not (raw_dir / "DJI_RAW.MP4").exists()
    assert (masters_root / "2026" / f"{proj_name}.mp4").exists()


def test_event_protected_best_of_retention_space_pressure_and_youtube_curation(tmp_path: Path):
    from agvs_core.storage_hygiene import (
        analyze_event_youtube_performance,
        apply_advisory_youtube_unlisting,
        evaluate_storage_pressure,
    )

    env = _create_mock_studio(tmp_path)
    rules = [
        {"folder": "2026/2026-09-Mallorca", "start_date": "2026-09-24", "end_date": "2026-11-25"},
        {"folder": "2026/2026-12-Palm_Springs", "start_date": "2026-11-30", "end_date": "2027-01-15"},
    ]

    # Seed 3 Mallorca prior-season projects + 1 active Palm Springs latest-event project
    specs = [
        ("2026-10-02_Mallorca_Sa_Calobra", "vid_calobra", ["vid_calobra", "vid_calobra_ru"], 2400, 95, 14, "public"),
        ("2026-10-08_Mallorca_Formentor", "vid_formen", ["vid_formen"], 1100, 42, 6, "public"),
        ("2026-10-12_Mallorca_Flat_Spin", "vid_flat", ["vid_flat"], 75, 0, 0, "public"),
        ("2026-12-10_Palm_Springs_Canyon", "vid_ps1", ["vid_ps1"], 640, 28, 5, "public"),
    ]
    mock_stats: dict[str, dict] = {}
    for pname, vid0, vids, views, likes, comments, priv in specs:
        cat_d = env["studio_root"] / "04_Project_Catalog" / "2026" / pname
        hot_d = env["hot_root"] / "2026" / pname
        cat_d.mkdir(parents=True)
        hot_d.mkdir(parents=True)
        (hot_d / "DJI_0001.MP4").write_bytes(b"4K" * 10000)
        (cat_d / "Storyboard.md").write_text("# Ride\nflickr_publishing: skip\n", encoding="utf-8")
        (cat_d / "lightroom_stills_imported.json").write_text(json.dumps({"imported_files": []}), encoding="utf-8")
        yt_meta = {"published_video_id": vid0, "published_youtube_url": f"https://www.youtube.com/watch?v={vid0}"}
        if len(vids) > 1:
            yt_meta["published_video_id_ru"] = vids[1]
        (cat_d / "youtube_metadata.json").write_text(json.dumps(yt_meta), encoding="utf-8")
        (cat_d / "project_manifest.json").write_text(
            json.dumps({"music_swell_opportunities": [{"label": f"{pname}_climb", "dur_s": 42.0}]}),
            encoding="utf-8",
        )
        mock_stats[vid0] = {"views": views, "likes": likes, "comments": comments, "privacy": priv}
        if len(vids) > 1:
            mock_stats[vids[1]] = {"views": 900, "likes": 35, "comments": 4, "privacy": priv}

    ps_cat = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-12-10_Palm_Springs_Canyon"
    ps_hot = env["hot_root"] / "2026" / "2026-12-10_Palm_Springs_Canyon"
    mal_cat = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-10-12_Mallorca_Flat_Spin"
    mal_hot = env["hot_root"] / "2026" / "2026-10-12_Mallorca_Flat_Spin"

    # 1. Latest major event ('2026/2026-12-Palm_Springs') is strictly protected locally for Best-Of / Director's Cuts!
    res_latest_purge = purge_published_raw_video(
        ps_cat,
        grace_days=0,
        today=dt.date(2026, 12, 16),
        raw_media_dir=ps_hot,
        studio_root=env["studio_root"],
        trip_rules=rules,
        confirm_purge=True,
    )
    assert res_latest_purge["status"] == "protected_latest_event_for_best_of"
    assert res_latest_purge["event_id"] == "2026/2026-12-Palm_Springs"
    assert (ps_hot / "DJI_0001.MP4").exists()

    res_latest_tier = stage_b_tier_hot_to_cold_ssd(
        ps_cat,
        tier_after_days=0,
        today=dt.date(2026, 12, 16),
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        studio_root=env["studio_root"],
        trip_rules=rules,
    )
    assert res_latest_tier["status"] == "retained_latest_event_local_for_best_of"

    # 2. Space-pressure gate blocks raw deletion on prior events when Mac SSD has ample room (250 GB >= 120 GB)!
    res_ample = purge_published_raw_video(
        mal_cat,
        grace_days=30,
        today=dt.date(2026, 12, 16),
        raw_media_dir=mal_hot,
        studio_root=env["studio_root"],
        trip_rules=rules,
        enforce_space_pressure=True,
        hot_free_gb=250.0,
        hot_warn_gb=120.0,
        confirm_purge=True,
    )
    assert res_ample["status"] == "retained_ample_disk_space"
    assert (mal_hot / "DJI_0001.MP4").exists()

    # Storage pressure advisor recommends nothing when healthy, and recommends offloading Mallorca (not Palm Springs!) when low
    adv_ok = evaluate_storage_pressure(
        env["studio_root"],
        today=dt.date(2026, 12, 16),
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        hot_free_gb_override=250.0,
        cold_free_gb_override=2500.0,
        trip_rules=rules,
    )
    assert adv_ok["recommended_action"] == "none_healthy"

    # 3. YouTube Analytics Best-Of ranking + >=45d low-interest advisory unlist curation
    perf = analyze_event_youtube_performance(
        env["studio_root"],
        event_id="2026/2026-09-Mallorca",
        today=dt.date(2026, 12, 16),
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        trip_rules=rules,
        stats_by_video_id=mock_stats,
        unlist_maturity_days=45,
    )
    assert perf["ranked_videos"][0]["project_name"] == "2026-10-02_Mallorca_Sa_Calobra"
    assert "2026-10-02_Mallorca_Sa_Calobra" in perf["best_of_hero_projects"]
    assert "2026-10-08_Mallorca_Formentor" in perf["best_of_hero_projects"]
    assert [c["project_name"] for c in perf["advisory_unlist_candidates"]] == ["2026-10-12_Mallorca_Flat_Spin"]

    # Requires explicit `--confirm` before flipping to unlisted
    blocked_unlist = apply_advisory_youtube_unlisting(perf["advisory_unlist_candidates"], confirm=False)
    assert blocked_unlist[0]["status"] == "requires_confirm"


def test_retired_ua_export_default_and_full_event_raw_vault_remining(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from agvs_core.storage_hygiene import scan_event_raw_corpus_for_best_of
    from agvs_core.timeline_builder import build_edition_export_plan, resolve_effective_edition_visual_mode

    env = _create_mock_studio(tmp_path)
    proj_name = "2026-10-08_Mallorca_Formentor"
    cat_d = env["studio_root"] / "04_Project_Catalog" / "2026" / proj_name
    cold_d = env["cold_root"] / "2026" / proj_name
    cat_d.mkdir(parents=True)
    cold_d.mkdir(parents=True)

    # 1. Even when `_RU.fcproj` exists and `edition_visual_mode` is default, routine Option A resolves to
    #    Primary 4K + Secondary 1080p Flickr (`localized_flickr_1080p`), and default export plan excludes UA!
    (cat_d / f"{proj_name}.fcproj").write_text("{}", encoding="utf-8")
    (cat_d / f"{proj_name}_RU.fcproj").write_text("{}", encoding="utf-8")
    (cat_d / "Storyboard.md").write_text("publishing_mode: option_a\n", encoding="utf-8")

    eff_mode = resolve_effective_edition_visual_mode(cat_d, {"primary_language": "en"})
    assert eff_mode == "localized_flickr_1080p"

    plan = build_edition_export_plan(proj_dir=cat_d, exports_dir=env["exports_root"] / "2026", edition_visual_mode=eff_mode)
    assert [r["edition"] for r in plan["filmcraft_renders"]] == ["en", "ru"]
    assert plan["filmcraft_renders"][0]["resolution"] == (3840, 2160)
    assert plan["filmcraft_renders"][1]["resolution"] == (1920, 1080)
    assert [r["edition"] for r in plan["ffmpeg_remuxes"]] == ["en", "ru"]

    # 1b. Regression for Dec 27 single-Russian film (`primary_language == "ru"` with default `edition_visual_mode`):
    #     MUST upgrade `"universal_4k_remux"` -> `"localized_4k_render"` so `_RU.fcproj` (Russian bookends, Russian V2
    #     cards, metric HUD) is rendered at 4K instead of remuxing Russian VO onto English `.fcproj` visuals!
    eff_mode_ru_prim = resolve_effective_edition_visual_mode(
        cat_d, {"primary_language": "ru", "edition_visual_mode": "universal_4k_remux"}
    )
    assert eff_mode_ru_prim == "localized_4k_render"
    plan_ru_only = build_edition_export_plan(
        proj_dir=cat_d,
        exports_dir=env["exports_root"] / "2026",
        edition_visual_mode=eff_mode_ru_prim,
        available_audio_langs=("ru",),
    )
    assert [r["edition"] for r in plan_ru_only["filmcraft_renders"]] == ["ru"]
    assert plan_ru_only["filmcraft_renders"][0]["resolution"] == (3840, 2160)
    assert plan_ru_only["ffmpeg_remuxes"][0]["video_source"].name.endswith("_RU.mp4")

    # 2. Full-Event Raw Corpus Re-Mining finds raw clips excluded from daily `timeline_spec.json` (`unreleased_vault_gems`)
    (cold_d / "DJI_USED.MP4").write_bytes(b"4K" * 100)
    (cold_d / "DJI_DROPPED_DESCENT.MP4").write_bytes(b"4K" * 100)
    (cat_d / "timeline_spec.json").write_text(
        json.dumps({"cuts": [{"cut_num": 1, "source": "DJI_USED.MP4", "src_in": 4.0, "dur": 12.0}]}),
        encoding="utf-8",
    )
    (cat_d / "project_manifest.json").write_text(
        json.dumps(
            {
                "media_inventory": [
                    {"filename": "DJI_USED.MP4", "duration_s": 60.0, "editorial": {"max_speed_mph": 18.0}},
                    {"filename": "DJI_DROPPED_DESCENT.MP4", "duration_s": 95.0, "editorial": {"max_speed_mph": 34.5, "max_power_w": 410}},
                ],
                "music_swell_opportunities": [{"filename": "DJI_DROPPED_DESCENT.MP4", "kind": "dynamic_descent"}],
            }
        ),
        encoding="utf-8",
    )

    rules = [{"folder": "2026/2026-09-Mallorca", "start_date": "2026-09-24", "end_date": "2026-11-25"}]
    vault = scan_event_raw_corpus_for_best_of(
        env["studio_root"],
        event_id="2026/2026-09-Mallorca",
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        trip_rules=rules,
    )
    assert vault["total_raw_clips"] == 2
    assert vault["total_unreleased_clips"] == 1
    assert len(vault["unreleased_vault_gems"]) == 1
    gem = vault["unreleased_vault_gems"][0]
    assert gem["filename"] == "DJI_DROPPED_DESCENT.MP4"
    assert gem["never_in_daily_cut"] is True
    assert "v3.3_scenic_swell:dynamic_descent" in gem["reasons"]


def test_resolve_cataloged_movie_still_photo_ids_excludes_unused_inventory_and_cross_year_img_wraparound(tmp_path: Path):
    lrcat_p = tmp_path / "test_movies.lrcat"
    conn = sqlite3.connect(lrcat_p)
    conn.executescript(
        """
        CREATE TABLE AgLibraryRootFolder (id_local INTEGER PRIMARY KEY, absolutePath TEXT);
        CREATE TABLE AgLibraryFolder (id_local INTEGER PRIMARY KEY, rootFolder INTEGER, pathFromRoot TEXT);
        CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, folder INTEGER, baseName TEXT, extension TEXT);
        CREATE TABLE Adobe_images (id_local INTEGER PRIMARY KEY, rootFile INTEGER);
        INSERT INTO AgLibraryRootFolder VALUES (1, '/Users/test/Pictures/');
        INSERT INTO AgLibraryFolder VALUES (10, 1, '2026/2026-12-Palm_Springs/');
        INSERT INTO AgLibraryFolder VALUES (20, 1, '2021/2021-02-06~12 Palm Springs/');
        INSERT INTO AgLibraryFolder VALUES (30, 1, '2024/2024-12-03 Cabo San Lucas/');
        -- 101: Current-trip still used in timeline_spec
        INSERT INTO AgLibraryFile VALUES (1001, 10, 'IMG_9816', 'HEIC');
        INSERT INTO Adobe_images VALUES (101, 1001);
        -- 102: Current-trip still mentioned ONLY in Storyboard inventory table (unused in built timeline)
        INSERT INTO AgLibraryFile VALUES (1002, 10, 'IMG_9899', 'HEIC');
        INSERT INTO Adobe_images VALUES (102, 1002);
        -- 201: Historical Panasonic flashback used in timeline_spec
        INSERT INTO AgLibraryFile VALUES (2001, 20, 'P1140814', 'DNG');
        INSERT INTO Adobe_images VALUES (201, 2001);
        -- 301: 2024 Cabo IMG_9356 colliding with a 2026 native iPhone counter wraparound
        INSERT INTO AgLibraryFile VALUES (3001, 30, 'IMG_9356', 'HEIC');
        INSERT INTO Adobe_images VALUES (301, 3001);
        -- 302: 2024 Cabo IMG_9572 genuinely cited as an LR flashback
        INSERT INTO AgLibraryFile VALUES (3002, 30, 'IMG_9572', 'DNG');
        INSERT INTO Adobe_images VALUES (302, 3002);
        """
    )
    conn.commit()
    conn.close()

    proj_d = tmp_path / "2026-12-10_Indian_Canyon_Directors_Cut"
    proj_d.mkdir()
    (proj_d / "Storyboard.md").write_text(
        "event_group: 2026/2026-12-Palm_Springs\n"
        "Inventory candidate not selected: IMG_9899.HEIC\n",
        encoding="utf-8",
    )
    (proj_d / "project_manifest.json").write_text(
        json.dumps(
            {
                "media_inventory": [
                    {"filename": "IMG_9816.HEIC", "creation_time_utc": "2026-12-10T18:00:00Z"},
                    {"filename": "IMG_9356.HEIC", "creation_time_utc": "2026-12-10T18:05:00Z"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (proj_d / "timeline_spec.json").write_text(
        json.dumps(
            {
                "cuts": [
                    {"cut_num": 1, "source": "polished_IMG_9816.jpg", "is_still": True},
                    {"cut_num": 2, "source": "P1140814_4k_hero.jpg", "is_still": True},
                    {"cut_num": 3, "source": "IMG_9356.jpg", "is_still": True},
                    {"cut_num": 4, "source": "IMG_9572.jpg", "is_still": True, "desc": "Dec 2024 Cabo (LR:IMG_9572.DNG)"},
                ],
                "overlays": [],
            }
        ),
        encoding="utf-8",
    )

    ids = resolve_cataloged_movie_still_photo_ids(proj_d, lrcat_path=lrcat_p)
    assert ids == [101, 201, 302]


def test_culled_and_deleted_still_is_tombstoned_and_never_reimported(tmp_path: Path):
    env = _create_mock_studio(tmp_path)
    cat_d = env["studio_root"] / "04_Project_Catalog" / "2026" / "2026-12-10_Cull_Test"
    raw_d = env["hot_root"] / "2026" / cat_d.name
    cat_d.mkdir(parents=True)
    raw_d.mkdir(parents=True)

    # Create 2 keeper stills spaced >2.5s apart (1 movie-used, 1 non-movie)
    (raw_d / "IMG_9816.HEIC").write_bytes(b"KEEP_ME_IN_LR" * 100)
    (raw_d / "IMG_9817.HEIC").write_bytes(b"MOVIE_ONLY_CULL_FROM_LR" * 100)
    now_t = time.time()
    os.utime(raw_d / "IMG_9816.HEIC", (now_t - 60.0, now_t - 60.0))
    os.utime(raw_d / "IMG_9817.HEIC", (now_t, now_t))
    (cat_d / "timeline_spec.json").write_text(
        json.dumps({"cuts": [{"cut_num": 1, "source": "IMG_9817.HEIC", "is_still": True}], "overlays": []}),
        encoding="utf-8",
    )

    lrcat_p = tmp_path / "cull.lrcat"
    conn = sqlite3.connect(lrcat_p)
    conn.executescript(
        """
        CREATE TABLE AgLibraryFolder (id_local INTEGER PRIMARY KEY, pathFromRoot TEXT);
        CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, folder INTEGER, baseName TEXT, extension TEXT);
        INSERT INTO AgLibraryFolder VALUES (1, 'Pictures/2026/2026-12-Palm_Springs/');
        """
    )
    conn.commit()
    conn.close()

    mcp_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_mcp(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        mcp_calls.append((tool, args))
        return {"success": True}

    # Run 1: Both stills imported and tombstoned in `00_Archive_Indexes/lightroom_imported_stills_ledger.json`
    r1 = import_project_keeper_stills_to_lightroom(
        cat_d,
        raw_media_dir=raw_d,
        pictures_root=env["pictures_root"],
        event_folder="2026/2026-12-Palm_Springs",
        lrcat_path=lrcat_p,
        studio_root=env["studio_root"],
        mcp_caller=fake_mcp,
    )
    assert sorted(r1["imported_files"]) == ["IMG_9816.HEIC", "IMG_9817.HEIC"]
    tombstones = load_lightroom_imported_stills_ledger(env["studio_root"])
    assert any("img_9817.heic" in k for k in tombstones)

    # Simulate user keeping IMG_9816 in LR, but rejecting & deleting IMG_9817 from BOTH LR catalog AND ~/Pictures disk!
    dest_dir = Path(r1["dest_dir"])
    (dest_dir / "IMG_9817.HEIC").unlink()
    conn = sqlite3.connect(lrcat_p)
    conn.execute("INSERT INTO AgLibraryFile VALUES (10, 1, 'IMG_9816', 'HEIC')")
    conn.commit()
    conn.close()

    # Even if per-project receipt were deleted, global tombstone ledger still prevents resurrecting IMG_9817!
    (cat_d / "lightroom_stills_imported.json").unlink()
    mcp_calls.clear()

    r2 = import_project_keeper_stills_to_lightroom(
        cat_d,
        raw_media_dir=raw_d,
        pictures_root=env["pictures_root"],
        event_folder="2026/2026-12-Palm_Springs",
        lrcat_path=lrcat_p,
        studio_root=env["studio_root"],
        mcp_caller=fake_mcp,
    )
    assert r2["imported_files"] == []
    assert r2["already_in_catalog"] == ["IMG_9816.HEIC"]
    assert r2["previously_reviewed_or_culled"] == ["IMG_9817.HEIC"]
    assert not (dest_dir / "IMG_9817.HEIC").exists()
    assert not any(t == "import_photos" for t, _ in mcp_calls)

    # `--force-reimport` explicitly overrides tombstone when requested
    r3 = import_project_keeper_stills_to_lightroom(
        cat_d,
        raw_media_dir=raw_d,
        pictures_root=env["pictures_root"],
        event_folder="2026/2026-12-Palm_Springs",
        lrcat_path=lrcat_p,
        studio_root=env["studio_root"],
        force_reimport=True,
        mcp_caller=fake_mcp,
    )
    assert r3["imported_files"] == ["IMG_9817.HEIC"]


def test_link_cold_repairs_crashplan_symlinks_and_skips_incomplete_restores(tmp_path: Path):
    from agvs_core.storage_hygiene import _CRASHPLAN_RESTORE_CWD_PREFIX, link_cold_folders_to_hot

    env = _create_mock_studio(tmp_path)
    arch_p = env["hot_root"] / "Archival_Pulls" / "LR_Published_4K" / "P1140814.jpg"
    arch_p.parent.mkdir(parents=True, exist_ok=True)
    arch_p.write_bytes(b"ARCHIVAL_JPG")

    # 1. Completed cold folder with CrashPlan-mangled relative symlinks + restored `.proxies/`
    p_done = "2026-11-10_Mallorca_Complete"
    cold_done = env["cold_root"] / "2026" / p_done
    hot_done = env["hot_root"] / "2026" / p_done
    cat_done = env["studio_root"] / "04_Project_Catalog" / "2026" / p_done
    for d in (cold_done, hot_done, cat_done):
        d.mkdir(parents=True, exist_ok=True)

    (cold_done / "DJI_0001.MP4").write_bytes(b"4K_VIDEO" * 100)
    (cold_done / ".proxies").mkdir()
    (cold_done / ".proxies" / "thumb.jpg").write_bytes(b"THUMB")
    # CrashPlan 12.2.0 prepends its daemon cwd to restored relative symlinks
    (cold_done / "P1140814.jpg").symlink_to(
        _CRASHPLAN_RESTORE_CWD_PREFIX + "../../Archival_Pulls/LR_Published_4K/P1140814.jpg"
    )
    (hot_done / "ride.gpx").write_text("<gpx/>", encoding="utf-8")
    (cat_done / "project_manifest.json").write_text(
        json.dumps({"media_inventory": [{"filename": "DJI_0001.MP4"}]}),
        encoding="utf-8",
    )

    # 2. Incomplete cold folder missing `DJI_0002.MP4` and holding `.cprestoretmp*`
    p_inc = "2026-12-05_Beetle_Incomplete"
    cold_inc = env["cold_root"] / "2026" / p_inc
    hot_inc = env["hot_root"] / "2026" / p_inc
    cat_inc = env["studio_root"] / "04_Project_Catalog" / "2026" / p_inc
    for d in (cold_inc, hot_inc, cat_inc):
        d.mkdir(parents=True, exist_ok=True)
    (cold_inc / ".cprestoretmp123").write_bytes(b"PARTIAL")
    (hot_inc / "IMG_9580.HEIC").write_bytes(b"STUB_HEIC")
    (cat_inc / "project_manifest.json").write_text(
        json.dumps({"media_inventory": [{"filename": "DJI_0002.MP4"}, {"filename": "IMG_9580.HEIC"}]}),
        encoding="utf-8",
    )

    res = link_cold_folders_to_hot(
        year="2026",
        hot_root=env["hot_root"],
        cold_root=env["cold_root"],
        studio_root=env["studio_root"],
    )
    by_name = {item["project_name"]: item for item in res["linked"]}

    assert by_name[p_done]["status"] == "merged_stub_and_symlinked"
    assert by_name[p_done]["repaired_symlinks"] == 1
    assert by_name[p_done]["removed_transient_dirs"] == 1
    assert hot_done.is_symlink() and hot_done.resolve() == cold_done.resolve()
    assert (cold_done / "ride.gpx").exists()
    assert not (cold_done / ".proxies").exists()
    assert (cold_done / "P1140814.jpg").exists() and (cold_done / "P1140814.jpg").resolve() == arch_p.resolve()

    # Incomplete folder is NOT prematurely turned into a symlink!
    assert by_name[p_inc]["status"] == "skipped_incomplete_restore"
    assert by_name[p_inc]["active_cprestoretmp"] is True
    assert by_name[p_inc]["missing_raw_count"] == 1
    assert not hot_inc.is_symlink()
    assert (hot_inc / "IMG_9580.HEIC").exists()


def test_stage_a_preserves_fcproj_heic_duplicate_jpg_in_scratch_and_resolver_converts_heic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agvs_core.timeline_builder import resolve_cut_media_path

    env = _create_mock_studio(tmp_path)
    proj_name = "2026-12-13_Rear_Mount_Test"
    cat_d = env["studio_root"] / "04_Project_Catalog" / "2026" / proj_name
    raw_d = env["hot_root"] / "2026" / proj_name
    cat_d.mkdir(parents=True)
    raw_d.mkdir(parents=True)

    heic_p = raw_d / "IMG_0044.heic"
    jpg_p = raw_d / "IMG_0044.jpg"
    heic_p.write_bytes(b"FAKE_HEIC_MASTER" * 40)
    jpg_p.write_bytes(b"DERIVED_JPEG" * 30)

    rel_jpg = os.path.relpath(str(jpg_p), str(cat_d))
    fc_p = cat_d / f"{proj_name}.fcproj"
    fc_p.write_text(
        json.dumps({"rel": rel_jpg, "abs": str(jpg_p)}),
        encoding="utf-8",
    )
    (cat_d / "Storyboard.md").write_text("# Test\nflickr_publishing: skip\n", encoding="utf-8")
    (cat_d / "youtube_metadata.json").write_text(
        json.dumps({"published_youtube_url": "https://www.youtube.com/watch?v=rmt123"}),
        encoding="utf-8",
    )

    res_a = stage_a_purge_published_transients(
        cat_d,
        raw_media_dir=raw_d,
        exports_dir=env["exports_root"] / "2026",
        cache_dir=env["cache_dir"],
        scratch_root=env["scratch_root"],
        studio_root=env["studio_root"],
        today=dt.date(2026, 12, 16),
    )
    assert res_a["scratch_retained_for_offline_playback"] is True
    assert not jpg_p.exists()
    scratch_jpg = env["scratch_root"] / "2026" / proj_name / "overlays" / "IMG_0044.jpg"
    assert scratch_jpg.exists()
    fc_data = json.loads(fc_p.read_text(encoding="utf-8"))
    assert fc_data["abs"] == str(scratch_jpg)
    assert (cat_d / fc_data["rel"]).resolve() == scratch_jpg.resolve()

    # Now delete the cached scratch JPEG and verify `resolve_cut_media_path` transparently re-converts `IMG_0044.heic`
    scratch_jpg.unlink()

    def fake_sips(cmd: list[str], **kwargs: Any) -> Any:
        out_idx = cmd.index("--out") + 1
        Path(cmd[out_idx]).write_bytes(b"SIPS_CONVERTED_JPEG")
        return None

    monkeypatch.setattr("agvs_core.timeline_builder.subprocess.run", fake_sips)
    resolved = resolve_cut_media_path(
        "IMG_0044.jpg",
        proj_dir=cat_d,
        overlays_dir=scratch_jpg.parent,
        raw_dir=raw_d,
    )
    assert resolved == scratch_jpg
    assert scratch_jpg.read_bytes() == b"SIPS_CONVERTED_JPEG"


def test_all_non_calibration_rover_stills_are_imported_and_lr_curated_skips_double_grading(tmp_path: Path):
    from agvs_core.camera_color_match import detect_camera_color_profile
    from agvs_core.storage_hygiene import discover_keeper_stills

    env = _create_mock_studio(tmp_path)
    proj_name = "2026-12-17_CV_Link_Opener"
    cat_d = env["studio_root"] / "04_Project_Catalog" / "2026" / proj_name
    raw_d = env["hot_root"] / "2026" / proj_name
    cat_d.mkdir(parents=True, exist_ok=True)
    raw_d.mkdir(parents=True, exist_ok=True)

    # 3 Rover stills on disk: 1 featured in Storyboard/timeline_spec, 1 unreferenced shot, 1 calibration
    (raw_d / "IMG_1797550961645.JPG").write_bytes(b"FEATURED_BLUE_DOOR_ROVER" * 100)
    (raw_d / "IMG_1797549999999.JPG").write_bytes(b"UNSELECTED_ROVER_SNAPSHOT" * 100)
    (raw_d / "IMG_1797544000000.JPG").write_bytes(b"CALIBRATION_BIGCLOCK_ROVER" * 100)

    (cat_d / "Storyboard.md").write_text(
        "Hero Cobalt Blue Door still: lr_curated/IMG_1797550961645.jpg\n",
        encoding="utf-8",
    )
    (cat_d / "project_manifest.json").write_text(
        json.dumps(
            {
                "media_inventory": [
                    {
                        "filename": "IMG_1797550961645.JPG",
                        "creation_time_utc": "2026-12-17T23:42:41Z",
                        "editorial": {"lat": 33.835, "lon": -116.551},
                    },
                    {
                        "filename": "IMG_1797549999999.JPG",
                        "creation_time_utc": "2026-12-17T23:20:00Z",
                        "editorial": {},
                    },
                    {
                        "filename": "IMG_1797544000000.JPG",
                        "creation_time_utc": "2026-12-17T21:40:00Z",
                        "editorial": {"calibration_clock_only": True},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    disc = discover_keeper_stills(raw_d, cat_d)
    assert sorted(k["filename"] for k in disc["keepers"]) == ["IMG_1797549999999.JPG", "IMG_1797550961645.JPG"]
    by_name = {k["filename"]: k for k in disc["keepers"]}
    assert by_name["IMG_1797550961645.JPG"]["is_featured"] is True
    assert by_name["IMG_1797549999999.JPG"]["is_featured"] is False
    assert disc["skipped_rover"] == []
    assert disc["skipped_calibration"] == ["IMG_1797544000000.JPG"]

    # Uncurated raw Rover still gets bleequp_rover LUT, whereas Lightroom-curated `lr_curated/` still is NEVER double-graded!
    assert detect_camera_color_profile("IMG_1797550961645.jpg", is_still=True) == "bleequp_rover"
    assert detect_camera_color_profile("lr_curated/IMG_1797550961645.jpg", is_still=True) is None
    assert detect_camera_color_profile("/Users/akomlik/Movies/2026/proj/lr_curated/IMG_0012.jpg", is_still=True) is None








