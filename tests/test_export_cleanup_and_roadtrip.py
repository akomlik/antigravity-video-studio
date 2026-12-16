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


def test_mutually_exclusive_option_a_1080p_flickr_vs_option_b_youtube_only_and_en_only_skip(tmp_path: Path) -> None:
    from agvs_core.timeline_builder import (
        resolve_effective_edition_visual_mode,
        should_render_secondary_ru_edition,
    )

    studio = tmp_path / "studio"

    # 1. Default Option A: renders 1080p Flickr RU (EVEN if spec mistakenly had `edition_visual_mode: "localized_4k"`)
    cat_a = studio / "04_Project_Catalog" / "2026" / "2026-12-16_Routine_Ride"
    cat_a.mkdir(parents=True)
    (cat_a / "Storyboard.md").write_text("publishing_mode: option_a\nflickr_publishing: ru\n", encoding="utf-8")
    assert should_render_secondary_ru_edition(cat_a, {}) is True
    assert resolve_effective_edition_visual_mode(cat_a, {"edition_visual_mode": "localized_4k"}) == "localized_flickr_1080p"

    # 2. English Only / Lab Exercise / Flickr Skip: ZERO secondary RU render!
    cat_en = studio / "04_Project_Catalog" / "2026" / "2026-12-16_EN_Only_Lab"
    cat_en.mkdir(parents=True)
    assert should_render_secondary_ru_edition(cat_en, {"publishing_mode": "en_only"}) is False
    assert should_render_secondary_ru_edition(cat_en, {"release_tier": "lab_exercise"}) is False
    assert should_render_secondary_ru_edition(cat_en, {"publishing_mode": "option_a", "flickr_publishing": "skip"}) is False

    # 3. Special Movie / Director's Cut (Option B): Dual 4K on YouTube, and Flickr is DROPPED ENTIRELY (`flickr_skipped=True`)!
    cat_b = studio / "04_Project_Catalog" / "2026" / "2026-12-10_Directors_Cut"
    cat_b.mkdir(parents=True)
    (cat_b / "Storyboard.md").write_text("publishing_mode: option_b\n", encoding="utf-8")
    (cat_b / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "published_youtube_url": "https://youtu.be/en_4k_id123",
                "published_editions": {"ru": {"video_id": "ru_4k_id456"}},
            }
        ),
        encoding="utf-8",
    )
    assert should_render_secondary_ru_edition(cat_b, {"edition_visual_mode": "localized_4k"}) is True
    assert resolve_effective_edition_visual_mode(cat_b, {"edition_visual_mode": "localized_4k"}) == "localized_4k_render"
    st_b = verify_project_publish_completion(cat_b, studio_root=studio)
    assert st_b["flickr_skipped"] is True
    assert st_b["ready_to_clean"] is True

