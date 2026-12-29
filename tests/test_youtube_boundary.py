"""YouTube API v3 boundary (`ua -> uk`), SHA-256 .srt caching, `unlisted` default, and Flickr cross-link tests (Commits 1 & 9)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from conftest import load_script_module


def test_ua_to_uk_wire_mapping_and_srt_sha256_skip(tmp_path: Path):
    yt = load_script_module("legacy_upload_yt", ".agents/skills/publish-youtube/scripts/upload_youtube_api.py")

    srt_en = tmp_path / "captions.en.srt"
    srt_ua = tmp_path / "captions.ua.srt"
    srt_en.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello Mallorca\n\n", encoding="utf-8")
    srt_ua.write_text("1\n00:00:01,000 --> 00:00:03,000\nПривіт Майорка\n\n", encoding="utf-8")

    en_hash = hashlib.sha256(srt_en.read_bytes()).hexdigest()
    meta_path = tmp_path / "youtube_metadata.json"
    meta = {
        "playlists": [],
        "srt_files": {"en": "captions.en.srt", "ua": "captions.ua.srt"},
        "caption_hashes": {"VID123:en": en_hash},
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    mock_yt = MagicMock()
    mock_yt.captions().list().execute.return_value = {
        "items": [
            {"id": "cap_en_1", "snippet": {"language": "en", "trackKind": "standard"}},
        ]
    }
    inserted_bodies = []

    def fake_insert(**kwargs):
        inserted_bodies.append(kwargs["body"])
        m = MagicMock()
        m.execute.return_value = {"id": "cap_uk_new"}
        return m

    mock_yt.captions().insert.side_effect = fake_insert

    yt.assign_playlists_and_captions(mock_yt, "VID123", meta, meta_path=meta_path)

    # EN was skipped because SHA-256 matched; UA was uploaded mapped strictly to wire code 'uk'!
    assert len(inserted_bodies) == 1
    assert inserted_bodies[0]["snippet"]["language"] == "uk"
    assert (tmp_path / "captions.ua.srt").exists(), "Local file must remain captions.ua.srt!"


def test_youtube_default_privacy_unlisted_and_storyboard_headline_and_flickr_cat_dir(
    femenia_dir: Path, tmp_path: Path
):
    from agvs_core.flickr_pub import extract_project_metadata
    from agvs_core.youtube_pub import (
        DEFAULT_YOUTUBE_PRIVACY_STATUS,
        resolve_thumbnail_headline,
        should_skip_video_insert_on_resume,
    )

    # 1. Default privacy status is strictly "unlisted" (never "private", which causes HTTP 403 on comments!)
    assert DEFAULT_YOUTUBE_PRIVACY_STATUS == "unlisted"

    # 2. Omitting CLI --thumb-text honors Storyboard.md Section 5 headline_text instead of hardcoded "SAVED AT THE GATE"
    headline = resolve_thumbnail_headline(
        cli_thumb_text=None,
        storyboard_thumb_cfg={"headline_text": "ZERO-T CLIMBING TAX"},
    )
    assert headline == "ZERO-T CLIMBING TAX"

    # 3. Idempotent resume check prevents duplicate 1,600-unit videos.insert when published_video_id exists
    assert should_skip_video_insert_on_resume({"published_video_id": "abc123xyz"}, force_reupload=False) is True
    assert should_skip_video_insert_on_resume({}, force_reupload=False) is False

    # 4. Flickr metadata extractor sets cat_dir so cross_link_flickr_on_youtube() actually runs!
    fmeta = extract_project_metadata(femenia_dir, tmp_path / "2026-11-05_Femenia_Climbing_RU.mp4")
    assert fmeta.get("cat_dir") == str(femenia_dir)

    # 5. Option 4 Mallorca Cycling group promo never emits #procyclehire or 1-line link-drop boilerplate
    from agvs_core.youtube_pub import build_facebook_promo

    promo = build_facebook_promo(
        tmp_path,
        meta={
            "project_name": "2026-11-10_Test_Mallorca",
            "title": "568W Harley Draft & Crocodile Beach Swim in Mallorca (32.6 mi)",
            "description": "Morning spin along the Bay of Pollença past Pro Cycle Hire and stone walls.\n\nFinished with garlic prawns at Cocodrilo and a 72°F swim.",
            "chapters": [],
            "localizations": {},
            "tags": ["Mallorca", "Crocodile Beach"],
        },
        live_url="https://www.youtube.com/watch?v=ngs-_Xc92_k",
    )
    opt4 = promo["options"]["option_4_mallorca_cycling_group"]
    assert "#procyclehire" not in opt4["post_text"].lower()
    assert "awesome morning ride on the island today" not in opt4["post_text"].lower()
    assert "first_comment" in opt4

    # 6. 3-Line Visual-First Facebook Law: Personal Feed options stay strictly <= 3 lines (zero 'See more' wall of text)
    for opt_key in ("option_1_direct_card", "option_2_direct_story", "option_3_bilingual", "option_4_mallorca_cycling_group"):
        lines = [ln for ln in promo["options"][opt_key]["post_text"].splitlines() if ln.strip()]
        assert len(lines) <= 3, f"{opt_key} exceeded 3 lines ({len(lines)} lines): {lines}"
    assert len(promo["options"]["option_1_direct_card"]["post_text"].splitlines()[0]) <= 170
    assert "first_comment" in promo["options"]["option_2_direct_story"]


def test_mobile_safe_youtube_and_strava_title_length_ceilings() -> None:
    from agvs_core.strava_intel import MAX_STRAVA_MOBILE_TITLE_CHARS, clean_strava_title_from_video_title
    from agvs_core.youtube_pub import MAX_YOUTUBE_MOBILE_TITLE_CHARS, compact_mobile_video_title

    long_raw = "Dialing In My Road Bike Camera Cockpit — Forward Blendr Mount, GPS Remote & 726W Palm Springs Ride"
    yt_short = compact_mobile_video_title(long_raw)
    assert len(yt_short) <= MAX_YOUTUBE_MOBILE_TITLE_CHARS
    assert yt_short == "Dialing In My Road Bike Camera Cockpit | Palm Springs"

    st_short = clean_strava_title_from_video_title(long_raw)
    assert len(st_short) <= MAX_STRAVA_MOBILE_TITLE_CHARS
    assert st_short == "Dialing In My Road Bike Camera Cockpit"

    curated_yt = "New Bike Camera Cockpit & GPS Remote | Palm Springs"
    assert compact_mobile_video_title(curated_yt) == curated_yt
    assert clean_strava_title_from_video_title(curated_yt) == "New Bike Camera Cockpit & GPS Remote"


def test_ru_primary_upload_auto_selects_ru_mp4_and_blocks_english_audio_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Regression test for Dec 27 `HgIScipWBeI` wrong-audio upload:
    When `default_audio_language == 'ru'`, `resolve_edition_matched_video_path` must switch
    `<proj>.mp4` (English VO remux) to `<proj>_RU.mp4` (Russian VO remux), and
    `assert_mp4_audio_matches_declared_language` must hard-block an `'eng'` audio stream on `'ru'`.
    """
    import agvs_core.youtube_pub as yp

    proj_dir = tmp_path / "04_Project_Catalog" / "2026" / "2026-12-27_CV_Link_w_Nina"
    proj_dir.mkdir(parents=True)
    exports_year = tmp_path / "Exports" / "2026"
    exports_year.mkdir(parents=True)
    monkeypatch.setattr(yp, "get_exports_dir", lambda: tmp_path / "Exports")

    en_mp4 = exports_year / "2026-12-27_CV_Link_w_Nina.mp4"
    ru_mp4 = exports_year / "2026-12-27_CV_Link_w_Nina_RU.mp4"
    en_mp4.write_bytes(b"fake_en" * 300)
    ru_mp4.write_bytes(b"fake_ru" * 300)

    meta_path = proj_dir / "youtube_metadata.json"
    meta = {
        "video_file": "2026-12-27_CV_Link_w_Nina.mp4",
        "default_language": "ru",
        "default_audio_language": "ru",
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    resolved = yp.resolve_edition_matched_video_path(meta_path, meta)
    assert resolved == ru_mp4

    monkeypatch.setattr(yp, "probe_mp4_audio_stream_language", lambda p: "eng" if p == en_mp4 else "rus")
    monkeypatch.setattr(yp, "probe_mp4_visual_edition_tag", lambda p: ("en", "localized_4k_render") if p == en_mp4 else ("ru", "localized_4k_render"))
    yp.assert_mp4_audio_matches_declared_language(ru_mp4, "ru")
    with pytest.raises(ValueError, match="Audio language mismatch blocked before upload"):
        yp.assert_mp4_audio_matches_declared_language(en_mp4, "ru")

    # Frankenstein guard: even if audio is 'rus', block upload if visual stream came from 'en' bookends/cards/HUD!
    frankenstein_mp4 = exports_year / "2026-12-27_Frankenstein_RU.mp4"
    frankenstein_mp4.write_bytes(b"fake_frankenstein" * 300)
    monkeypatch.setattr(yp, "probe_mp4_audio_stream_language", lambda p: "rus")
    monkeypatch.setattr(yp, "probe_mp4_visual_edition_tag", lambda p: ("en", "universal_4k_remux"))
    with pytest.raises(ValueError, match="Visual edition mismatch blocked before upload"):
        yp.assert_mp4_audio_matches_declared_language(frankenstein_mp4, "ru", require_localized_visuals=True)

    # Verify Flickr pre-upload gate also enforces visual + audio edition parity before uploading
    import agvs_core.flickr_pub as fp

    with pytest.raises(ValueError, match="Visual edition mismatch blocked before upload"):
        fp.upload_video_to_flickr(
            session=None,
            video_path=frankenstein_mp4,
            title="Каталка-болталка с Ниной",
            description="Солнечная прогулка в Палм-Спрингс.",
            tags="cycling",
            expected_edition="ru",
        )
