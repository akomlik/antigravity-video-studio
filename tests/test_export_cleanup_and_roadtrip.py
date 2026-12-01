"""Unit tests for `agvs_core.export_cleanup` and `agvs_core.roadtrip_offline`."""

from __future__ import annotations

import json
from pathlib import Path

from agvs_core.export_cleanup import (
    cleanup_verified_project_exports,
    match_project_export_files,
    verify_project_publish_completion,
)


def test_strict_export_prefix_matching(tmp_path: Path) -> None:
    exp = tmp_path / "Exports" / "2026"
    exp.mkdir(parents=True)
    for fname in [
        "2026-11-16_Nina_Zumba.mp4",
        "2026-11-16_Nina_Zumba_RU.mp4",
        "2026-11-16_Nina_Zumba_RU_1080p.mp4",
        "2026-11-16_Nina_Zumba.en_US.srt",
        "2026-11-16_Nina_Zumba_Sequel.mp4",  # must NOT match!
        "2026-11-16_Ride_Zumba_Swim.mp4",    # must NOT match!
    ]:
        (exp / fname).write_bytes(b"0" * 1024)

    matched = [p.name for p in match_project_export_files(exp, "2026-11-16_Nina_Zumba")]
    assert matched == [
        "2026-11-16_Nina_Zumba.en_US.srt",
        "2026-11-16_Nina_Zumba.mp4",
        "2026-11-16_Nina_Zumba_RU.mp4",
        "2026-11-16_Nina_Zumba_RU_1080p.mp4",
    ]


def test_cleanup_protects_until_both_yt_and_flickr_complete(tmp_path: Path) -> None:
    studio = tmp_path / "studio"
    cat_dir = studio / "04_Project_Catalog" / "2026" / "2026-11-24_Last_Ride"
    exp_dir = tmp_path / "Exports" / "2026"
    cat_dir.mkdir(parents=True)
    exp_dir.mkdir(parents=True)

    mp4_en = exp_dir / "2026-11-24_Last_Ride.mp4"
    mp4_ru = exp_dir / "2026-11-24_Last_Ride_RU.mp4"
    mp4_en.write_bytes(b"x" * 2048)
    mp4_ru.write_bytes(b"x" * 2048)

    # 1. Only YouTube uploaded -> MUST protect both MP4s
    meta_path = cat_dir / "youtube_metadata.json"
    meta_path.write_text(json.dumps({"published_video_id": "abc12345678"}), encoding="utf-8")
    res1 = cleanup_verified_project_exports(cat_dir, exports_dir=exp_dir, studio_root=studio)
    assert not res1["deleted"]
    assert mp4_en.exists() and mp4_ru.exists()

    # 2. Flickr also uploaded -> MUST delete both MP4s and stamp metadata
    meta_path.write_text(
        json.dumps(
            {
                "published_video_id": "abc12345678",
                "published_flickr_url": "https://www.flickr.com/photos/apkom/999/",
            }
        ),
        encoding="utf-8",
    )
    res2 = cleanup_verified_project_exports(cat_dir, exports_dir=exp_dir, studio_root=studio)
    assert res2["deleted"]
    assert not mp4_en.exists() and not mp4_ru.exists()
    updated_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert "exports_cleaned_at" in updated_meta


def test_cleanup_allows_explicit_flickr_skip(tmp_path: Path) -> None:
    studio = tmp_path / "studio"
    cat_dir = studio / "04_Project_Catalog" / "2026" / "2026-11-28_Mt.Eden_Loop"
    cat_dir.mkdir(parents=True)
    (cat_dir / "youtube_metadata.json").write_text(
        json.dumps({"published_youtube_url": "https://youtu.be/xyz98765432"}), encoding="utf-8"
    )
    (cat_dir / "Storyboard.md").write_text("flickr_publishing: skip\n", encoding="utf-8")
    st = verify_project_publish_completion(cat_dir, studio_root=studio)
    assert st["ready_to_clean"] is True
    assert st["flickr_skipped"] is True
