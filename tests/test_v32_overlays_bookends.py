"""Fast (< 1s) v3.2 unit tests for bilingual V3 speech cards, mobile outro credits, live Polaroid bookends, shaded offline maps, and split-screen corner labels."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from agvs_core.bookends import (
    BOOKENDS_CACHE_VERSION,
    DEFAULT_OUTRO_DURATION_S,
    MAX_OUTRO_CREDIT_BULLETS,
    OUTRO_CREDIT_FONT_MAX_PT,
    OUTRO_CREDIT_FONT_MIN_PT,
     composite_intro_bookend_mp4,
    composite_outro_bookend_mp4,
    compute_bookends_cache_hash,
    extract_project_bookends_spec,
    fetch_and_render_vintage_basemap,
    measure_bookend_polaroid_motion,
    render_intro_canvas_4k,
    render_outro_canvas_4k,
    sanitize_and_cap_outro_credits,
    sanitize_bookend_display_text,
    sanitize_credit_text,
)
from agvs_core.config import find_binary
from agvs_core.filmcraft_graphics import is_vector_graphic_overlay
from agvs_core.multicam_lab import render_lab_overlay_png
from agvs_core.vintage_cards import (
    COLOR_CRIMSON,
    COLOR_ESPRESSO_INK,
    DEFAULT_SPEECH_MAX_CHARS_PER_PAGE,
    DEFAULT_SPLIT_LEFT_LABEL,
    DEFAULT_SPLIT_RIGHT_LABEL,
    FOREIGN_SPEECH_SCAN_CACHE_VERSION,
    ForeignSpeechCoverageError,
    _expand_auto_paginated_sub_items,
    assert_foreign_speech_v3_coverage,
    ensure_foreign_speech_v3_cards,
    paginate_speech_segments,
    render_corner_map_widget,
    render_declarative_overlays,
    render_split_screen_labels_png,
    render_translation_subtitle_card,
    sanitize_v2_badge_text,
    sanitize_whisper_spoken_text,
)


def test_v3_speech_cards_force_4k_png_and_bilingual_60_76_hierarchy(tmp_path: Path) -> None:
    ov_dir = tmp_path / "overlays"
    spec_overlays = [
        {
            "kind": "character_badge",
            "file": "badge_01.png",
            "start_s": 1.0,
            "dur_s": 3.5,
            "position": "top_left",
            "title": "Whitewater Levee",
            "subtitle": "29.2 mph Desert Tailwind",
        },
        {
            "kind": "translation_subtitle",
            "file": "sub_cut36_nina.png",
            "start_s": 362.3,
            "dur_s": 4.2,
            "spoken_lang": "ru",
            "spoken": "Новое место, как на Майорке!",
            "english": "A brand-new spot, just like Mallorca!",
            "russian": "Новое место, как на Майорке!",
        },
        {
            "kind": "translation_subtitle",
            "file": "sub_cut12_en_ride.png",
            "start_s": 94.0,
            "dur_s": 3.5,
            "spoken_lang": "en",
            "spoken": "Twenty-nine miles an hour on the levee!",
            "english": "Twenty-nine miles an hour on the levee!",
            "russian": "Сорок семь километров в час по дамбе!",
        },
    ]

    rendered = render_declarative_overlays(spec_overlays, ov_dir, overlay_render_mode="vector_graphics")
    # V2 badge keeps vector graphics mode, whereas ALL V3 translation_subtitle cards force deterministic 4K PNGs!
    assert is_vector_graphic_overlay(rendered["en"][0])
    assert not is_vector_graphic_overlay(rendered["en"][1])
    assert not is_vector_graphic_overlay(rendered["ru"][1])
    assert (ov_dir / "sub_cut36_nina_en.png").exists()
    assert (ov_dir / "sub_cut12_en_ride_ru.png").exists()

    # Verify EN edition on RU speech: Line 1 = 60pt Crimson RU spoken original; Line 2 = 76pt Espresso Bold EN translation
    meta_en = render_translation_subtitle_card(
        spoken_text="Новое место, как на Майорке!",
        translation_text="A brand-new spot, just like Mallorca!",
        out_png=None,
        single_language=False,
        target_lang="en",
        return_layout_meta=True,
    )
    assert meta_en["single_language"] is False
    assert meta_en["spoken_font_pt"] == 60
    assert meta_en["translation_font_pt"] == 76
    assert meta_en["spoken_y"] < meta_en["translation_y"]

    with Image.open(ov_dir / "sub_cut36_nina_en.png") as im:
        assert im.size == (3840, 2160)
        cx1, cy1, cx2, cy2 = meta_en["card_box"]
        mid_y = (meta_en["spoken_y"] + meta_en["translation_y"]) // 2
        top_band = im.crop((cx1 + 40, meta_en["spoken_y"], cx2 - 40, mid_y))
        bot_band = im.crop((cx1 + 40, meta_en["translation_y"], cx2 - 40, cy2 - 20))
        top_rgbs = {(r, g, b) for _c, (r, g, b, a) in (top_band.getcolors(100_000) or []) if a > 220}
        bot_rgbs = {(r, g, b) for _c, (r, g, b, a) in (bot_band.getcolors(100_000) or []) if a > 220}
        assert any(
            abs(r - COLOR_CRIMSON[0]) <= 8 and abs(g - COLOR_CRIMSON[1]) <= 8 and abs(b - COLOR_CRIMSON[2]) <= 8
            for (r, g, b) in top_rgbs
        ), "Line 1 spoken original must render in 60pt Postmark Crimson!"
        assert any(
            abs(r - COLOR_ESPRESSO_INK[0]) <= 8 and abs(g - COLOR_ESPRESSO_INK[1]) <= 8 and abs(b - COLOR_ESPRESSO_INK[2]) <= 8
            for (r, g, b) in bot_rgbs
        ), "Line 2 target-language translation must render in 76pt Espresso Bold!"

    # Verify RU edition on EN speech: Line 1 = 60pt Crimson EN spoken original; Line 2 = 76pt Espresso Bold RU translation
    meta_ru = render_translation_subtitle_card(
        spoken_text="Twenty-nine miles an hour on the levee!",
        translation_text="Сорок семь километров в час по дамбе!",
        out_png=None,
        single_language=False,
        target_lang="ru",
        return_layout_meta=True,
    )
    assert meta_ru["spoken_font_pt"] == 60
    assert meta_ru["translation_font_pt"] == 76
    assert meta_ru["spoken_y"] < meta_ru["translation_y"]

    # Same-language clarity card keeps crisp 76pt Espresso Bold
    meta_same = render_translation_subtitle_card(
        translation_text="Clean mobile-legible clarity subtitle!",
        out_png=None,
        single_language=True,
        target_lang="en",
        return_layout_meta=True,
    )
    assert meta_same["single_language"] is True
    assert meta_same["translation_font_pt"] == 76


def test_default_48_char_wrapping_and_synchronized_bilingual_pagination(tmp_path: Path) -> None:
    assert DEFAULT_SPEECH_MAX_CHARS_PER_PAGE == 48
    spoken_ru = (
        "И я делаю проездка-болталка по пустынной дамбе. "
        "Двадцать миль пролетели вообще как с куста сегодня!"
    )
    trans_en = (
        "I am recording a rolling chat ride along the levee. "
        "Twenty desert miles flew right by effortlessly today!"
    )
    pages = paginate_speech_segments(trans_en, start_s=332.0, total_dur_s=6.4)
    assert len(pages) >= 2
    assert sum(p["dur_s"] for p in pages) == pytest.approx(6.4, abs=0.03)

    ov_dir = tmp_path / "paginated_ov"
    res = render_declarative_overlays(
        [
            {
                "kind": "translation_subtitle",
                "file": "sub_cut35.png",
                "start_s": 332.0,
                "dur_s": 6.4,
                "spoken_lang": "ru",
                "spoken": spoken_ru,
                "english": trans_en,
                "russian": spoken_ru,
            }
        ],
        ov_dir,
        canvas_size=(960, 540),
        overlay_render_mode="vector_graphics",
    )
    assert len(res["en"]) == len(pages)
    for idx, item in enumerate(res["en"], start=1):
        assert not is_vector_graphic_overlay(item)
        p_png = ov_dir / item["file"]
        assert p_png.exists()
        with Image.open(p_png) as im:
            assert im.size == (960, 540)
            bbox = im.getbbox()
            assert bbox is not None
            assert bbox[0] >= 30 and bbox[2] <= 930, f"Page {idx} overflowed horizontal safe bounds: {bbox}"

    # Regression guard (#18 Bug 1): Cut 35 2-sentence bilingual card must align at sentence boundaries
    # (NEVER scrambling Sentence 2's `«О, кстати —»` against Sentence 1's `"'Ride-and-Ramble'!"` or emitting a 1.4s flash page!)
    cut35_expanded = _expand_auto_paginated_sub_items(
        {
            "kind": "translation_subtitle",
            "file": "sub_cut35_boltalka_ru.png",
            "start_s": 331.8,
            "dur_s": 13.0,
            "spoken_lang": "ru",
            "spoken": "...и я делаю «проездку-болталку», это по аналогии! О, кстати — двадцать миль, как с куста!",
            "english": "...and by analogy I'm doing my 'Ride-and-Ramble'! Oh, by the way—twenty miles, easy as pie!",
        }
    )
    assert len(cut35_expanded) == 2
    assert cut35_expanded[0]["spoken"] == "...и я делаю «проездку-болталку», это по аналогии!"
    assert cut35_expanded[0]["english"] == "...and by analogy I'm doing my 'Ride-and-Ramble'!"
    assert cut35_expanded[1]["spoken"] == "О, кстати — двадцать миль, как с куста!"
    assert cut35_expanded[1]["english"] == "Oh, by the way—twenty miles, easy as pie!"
    assert min(float(p["dur_s"]) for p in cut35_expanded) >= 4.0


def test_foreign_a1_speech_coverage_validator_and_mixed_cut_expansion(tmp_path: Path) -> None:
    cuts = [
        {"cut_num": 35, "source": "DJI_20261214144743_0020_D.MP4", "src_in": 184.0, "dur": 12.0, "a1_gain": 0.0},
        {"cut_num": 36, "source": "VIDEO_1797288795935.MP4", "src_in": 4.0, "dur": 20.5, "a1_gain": 0.0},
    ]
    # Simulate mixed EN + RU inside Cut 36 + pure RU in Cut 35 (QA #05 Chasing Ravens benchmark pattern)
    transcripts_map = {
        "DJI_20261214144743_0020_D.MP4": {
            "language": "en",
            "segments": [
                {
                    "start": 185.2,
                    "end": 191.4,
                    "lang": "ru",
                    "text": "И я делаю проездка болталка, двадцать миль как с куста.",
                    "english": "Doing a rolling chat ride — twenty miles flew right by.",
                }
            ],
        },
        "VIDEO_1797288795935.MP4": {
            "language": "en",
            "segments": [
                {
                    "start": 5.0,
                    "end": 8.4,
                    "lang": "en",
                    "text": "Look at Nina waving from our sunny patio!",
                    "russian": "Смотрите, Нина машет нам с солнечного патио!",
                },
                {
                    "start": 17.8,
                    "end": 22.1,
                    "lang": "ru",
                    "text": "Новое место, как на Майорке, новое место!",
                    "english": "A brand-new spot, just like Mallorca, a new spot!",
                },
            ],
        },
    }
    # Legacy overlay mistakenly covered only the English half of Cut 36 and missed Cut 35 + Cut 36 Nina RU!
    partial_overlays = [
        {
            "kind": "translation_subtitle",
            "file": "sub_cut36_open.png",
            "start_s": 13.0,
            "dur_s": 3.4,
            "spoken_lang": "en",
            "spoken": "Look at Nina waving from our sunny patio!",
            "english": "Look at Nina waving from our sunny patio!",
            "russian": "Смотрите, Нина машет нам с солнечного патио!",
        }
    ]

    with pytest.raises(ForeignSpeechCoverageError):
        assert_foreign_speech_v3_coverage(
            partial_overlays,
            cuts,
            edition="en",
            offline_transcripts=transcripts_map,
            run_whisper=False,
        )

    expanded = ensure_foreign_speech_v3_cards(
        partial_overlays,
        cuts,
        edition="en",
        offline_transcripts=transcripts_map,
        run_whisper=False,
    )
    expanded = ensure_foreign_speech_v3_cards(
        expanded,
        cuts,
        edition="ru",
        offline_transcripts=transcripts_map,
        run_whisper=False,
    )
    assert len(expanded) >= 3

    ov_dir = tmp_path / "cov_ov"
    rendered = render_declarative_overlays(expanded, ov_dir, canvas_size=(960, 540), overlay_render_mode="vector_graphics")
    # Both EN and RU editions now have 100% deterministic V3 coverage of foreign A1 speech!
    segs_en = assert_foreign_speech_v3_coverage(
        expanded,
        cuts,
        edition="en",
        expanded_overlays=rendered["en"],
        offline_transcripts=transcripts_map,
        run_whisper=False,
    )
    segs_ru = assert_foreign_speech_v3_coverage(
        expanded,
        cuts,
        edition="ru",
        expanded_overlays=rendered["ru"],
        offline_transcripts=transcripts_map,
        run_whisper=False,
    )
    assert len(segs_en) == 2
    assert len(segs_ru) == 1

    # Regression guard (#18 Bug 2): Whisper turn hyphens, nested quotes & mixed Latin+Cyrillic BPE tokens (`Novое` -> `Новое`)
    raw_nina = '- Oh! - "Novое место, как на Майорке, новое место!"'
    cleaned_nina = sanitize_whisper_spoken_text(raw_nina, spoken_lang="ru")
    assert cleaned_nina == "О! Новое место, как на Майорке, новое место!"
    assert sanitize_whisper_spoken_text("А теперь включаем Ultra-Wide!", spoken_lang="ru") == "А теперь включаем Ultra-Wide!"

    # Stale `.foreign_speech_scan_cache.json` `wh:` keys & unsanitized `overlays_spec` entries are invalidated/cleaned automatically
    stale_cache_dir = tmp_path / "stale_cache_ov"
    stale_cache_dir.mkdir()
    stale_cache_file = stale_cache_dir / ".foreign_speech_scan_cache.json"
    stale_cache_file.write_text(
        json.dumps({"wh:VIDEO_1797288795935.MP4:17.50:8.00": [{"start_s": 17.8, "end_s": 22.1, "language": "ru", "text": raw_nina}]}),
        encoding="utf-8",
    )
    healed_ovs = ensure_foreign_speech_v3_cards(
        [
            {
                "kind": "translation_subtitle",
                "file": "sub_auto_cut36_3616_ru.png",
                "start_s": 30.8,
                "dur_s": 4.8,
                "spoken_lang": "ru",
                "spoken": raw_nina,
                "english": "A new spot—just like in Mallorca, a new spot!",
            }
        ],
        cuts,
        edition="en",
        overlays_dir=stale_cache_dir,
        offline_transcripts=transcripts_map,
        run_whisper=False,
    )
    nina_ov = next(o for o in healed_ovs if o["file"] == "sub_auto_cut36_3616_ru.png")
    assert nina_ov["spoken"] == "О! Новое место, как на Майорке, новое место!"
    reloaded_cache = json.loads(stale_cache_file.read_text(encoding="utf-8"))
    assert reloaded_cache.get("_cache_version") == FOREIGN_SPEECH_SCAN_CACHE_VERSION
    assert not any(k.startswith("wh:") for k in reloaded_cache)


def test_mobile_outro_credits_cap_6_bullets_44_50pt_and_hold_duration(tmp_path: Path) -> None:
    proj_dir = tmp_path / "2026-12-14_Credit_Density_Probe"
    proj_dir.mkdir()
    (proj_dir / "Storyboard.md").write_text(
        "## 5. Production & YouTube Publishing Spec\n```yaml\noutro_duration_s: 4.5\n```\n",
        encoding="utf-8",
    )
    extracted = extract_project_bookends_spec(proj_dir)
    assert extracted["outro_duration_s"] >= DEFAULT_OUTRO_DURATION_S >= 5.5
    # >= 4.5s readable hold even before a 0.8s closing dip_to_black
    assert extracted["outro_duration_s"] - 0.8 >= 4.5

    h1 = compute_bookends_cache_hash({"place_name": "PALM SPRINGS"})
    assert len(h1) == 16
    assert BOOKENDS_CACHE_VERSION == "v3.2.5_human_5unit_speed_rounding"

    # Regression guard (#56): Ban silly decimal/scientific speeds (`29.2 MPH`, `29 MPH`, `47,0 КМ/Ч`) & redundant HUD telemetry dumps
    # on bookends & V2 badges while leaving total route `distance_mi` and V3 spoken dialogue untouched!
    assert sanitize_bookend_display_text("RAVEN SPRINT & CV LINK LOOP (29.2 MPH)") == "RAVEN SPRINT & CV LINK LOOP"
    assert sanitize_bookend_display_text("ГОНКА С ВОРОНАМИ НА CV LINK (47 КМ/Ч)") == "ГОНКА С ВОРОНАМИ НА CV LINK"
    assert (
        sanitize_bookend_display_text("RACING RAVENS AT 29.2 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K")
        == "RACING RAVENS AT 30 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K"
    )
    assert (
        sanitize_bookend_display_text("RACING RAVENS AT 29 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K")
        == "RACING RAVENS AT 30 MPH ON CV LINK — MY RIDE-AND-RAMBLE 4K"
    )
    assert (
        sanitize_bookend_display_text("НАПЕРЕГОНКИ С ВОРОНАМИ (47,0 КМ/Ч) — ВЕЛО-ПРОЕЗДКА-БОЛТАЛКА 4K")
        == "НАПЕРЕГОНКИ С ВОРОНАМИ — ВЕЛО-ПРОЕЗДКА-БОЛТАЛКА 4K"
    )
    assert (
        sanitize_credit_text("2021 Trek Émonda SLR 9 Di2 (Shimano FC-R9100-P · 743 W Peak Power)")
        == "2021 Trek Émonda SLR 9 Di2 (Shimano FC-R9100-P)"
    )
    assert (
        sanitize_credit_text("2021 Trek Émonda SLR 9 Di2 (мощемер FC-R9100-P · пик 743 Вт)")
        == "2021 Trek Émonda SLR 9 Di2 (мощемер FC-R9100-P)"
    )
    assert (
        sanitize_credit_text("The Whitewater Levee Raven Colony — 6 Pacesetters Banking at 29.2 MPH")
        == "The Whitewater Levee Raven Colony — 6 Pacesetters"
    )
    assert (
        sanitize_credit_text("Стая воронов на дамбе Уайтуотер — 6 крылатых соперников на скорости 47 км/ч")
        == "Стая воронов на дамбе Уайтуотер — 6 крылатых соперников"
    )
    assert sanitize_v2_badge_text("CV LINK RAVEN RACE · 29.2 MPH") == "CV LINK RAVEN RACE"
    assert sanitize_v2_badge_text("ГОНКА С ВОРОНАМИ · 47,0 КМ/Ч") == "ГОНКА С ВОРОНАМИ"
    assert sanitize_v2_badge_text("6 Ravens & Wing Shadows Ahead · 262 W Avg / 450 W Surge") == "6 Ravens & Wing Shadows Ahead"
    assert sanitize_v2_badge_text("6 воронов над передним колесом · 262 Вт ср. / 450 Вт рывок") == "6 воронов над передним колесом"

    v2_clean_res = render_declarative_overlays(
        [
            {
                "kind": "character_badge",
                "file": "badge_03_raven_sprint.png",
                "start_s": 125.6,
                "dur_s": 3.8,
                "position": "top_left",
                "title": "CV LINK RAVEN RACE · 29.2 MPH",
                "subtitle": "6 Ravens & Wing Shadows Ahead · 262 W Avg / 450 W Surge",
                "title_ru": "ГОНКА С ВОРОНАМИ · 47,0 КМ/Ч",
                "subtitle_ru": "6 воронов над передним колесом · 262 Вт ср. / 450 Вт рывок",
            }
        ],
        tmp_path / "v2_clean_ov",
        skip_render=True,
        overlay_render_mode="vector_graphics",
    )
    assert v2_clean_res["en"][0]["vector_graphic"]["title"] == "CV LINK RAVEN RACE"
    assert v2_clean_res["en"][0]["vector_graphic"]["subtitle"] == "6 Ravens & Wing Shadows Ahead"
    assert v2_clean_res["ru"][0]["vector_graphic"]["title"] == "ГОНКА С ВОРОНАМИ"
    assert v2_clean_res["ru"][0]["vector_graphic"]["subtitle"] == "6 воронов над передним колесом"

    # Regression guard (#18 Bug 3 & #27): Never leave dangling prepositions (`Banking at...`), unmatched `)` (`Garmin Edge 1040)`),
    # orphaned weather stubs (`· Погода)`), or Mallorca fuel defaults on non-Mallorca projects!
    assert not sanitize_credit_text("The Whitewater Levee Raven Colony – 6 Pacesetters Banking at...").endswith(("at…", "at...", " at", "Banking…"))
    assert sanitize_credit_text("DJI Osmo Action 5 Pro & BleeqUP Rover · Garmin Edge 1040)") == "DJI Osmo Action 5 Pro & BleeqUP Rover · Garmin Edge 1040"
    assert sanitize_credit_text("Га́рмин Edge 1040 · Погода)") == "Гармин Edge 1040"

    ps_dir = tmp_path / "2026-12-14_HB_Test_Chasing_Ravens"
    ps_dir.mkdir()
    (ps_dir / "timeline_spec.json").write_text(
        json.dumps({"bookends": {"place_name": "PALM SPRINGS & COACHELLA VALLEY", "place_name_ru": "ПАЛМ-СПРИНГС И ДОЛИНА КОАЧЕЛЛА"}}),
        encoding="utf-8",
    )
    ps_spec = extract_project_bookends_spec(ps_dir)
    assert ps_spec["fuel_sponsors"] == ""
    assert ps_spec["fuel_sponsors_ru"] == ""
    ps_cred_en = sanitize_and_cap_outro_credits(ps_spec, is_ru=False)
    ps_cred_ru = sanitize_and_cap_outro_credits(ps_spec, is_ru=True)
    assert ps_cred_en["fuel"] == [] and "mallorca" not in " ".join(ps_cred_en["all_bullets"]).lower()
    assert ps_cred_ru["fuel"] == [] and "майорк" not in " ".join(ps_cred_ru["all_bullets"]).lower()

    mal_dir = tmp_path / "2026-11-10_Mallorca_Bonaire"
    mal_dir.mkdir()
    (mal_dir / "timeline_spec.json").write_text(json.dumps({"bookends": {"place_name": "MALLORCA"}}), encoding="utf-8")
    mal_spec = extract_project_bookends_spec(mal_dir)
    assert "Mallorca Espresso" in mal_spec["fuel_sponsors"]

    verbose_spec = {
        "cast_credits": [
            "Alexander Komlik — Rider, Storyteller, Cinematographer & Editor",
            "The Whitewater Levee Raven Colony — 6 Pacesetters Banking at 29.2 MPH",
            "Nina Komlik — Co-Star, Desert Navigator & Patio Welcome",
            "Coachella Valley Peloton — Morning Tailwind Paceline",
        ],
        "steed_credit": "2021 Trek Émonda SLR 9 (Project One Ultralight · SRAM RED AXS Power Meter)",
        "tech_credits": [
            "DJI Osmo Action 5 Pro (180° Post-Rotated 4K30 10-bit + Wireless DJI Mic Mini)",
            "BleeqUP Rover AI Glasses (Eye-Level 2.7K Lateral Head-Turn Camera)",
            "Garmin Edge 1040 · Verified myWindsock Weather (73°F / 23°C Desert Sun) · 0.242 m² CdA Aero Report",
            "myWindsock Headwind Yaw Angle 14° · Air Density rho=1.184 kg/m3",
        ],
        "fuel_sponsors": "Palm Springs Espresso · Medjool Dates & Desert Sunshine",
    }
    capped = sanitize_and_cap_outro_credits(verbose_spec)
    assert 1 <= capped["total_bullets"] <= MAX_OUTRO_CREDIT_BULLETS == 6
    assert OUTRO_CREDIT_FONT_MIN_PT <= capped["font_pt"] <= OUTRO_CREDIT_FONT_MAX_PT
    joined = " | ".join(capped["all_bullets"]).lower()
    assert "mywindsock" not in joined
    assert "cda" not in joined
    assert "rho=" not in joined
    for b_line in capped["all_bullets"]:
        last_word = b_line.rstrip("…. ").split()[-1].lower()
        assert last_word not in {"at", "in", "on", "of", "with", "and", "the", "for", "to", "на", "в", "с", "и", "по"}, b_line

    meta = render_outro_canvas_4k(verbose_spec, None, return_layout_meta=True)
    assert isinstance(meta, dict)
    assert meta["total_bullets"] <= 6
    assert 44 <= meta["font_pt"] <= 50
    rx0, _ry0, rx1, _ry1 = meta["receipt_box"]
    for bx0, _by0, bx1, _by1 in meta["bullet_boxes"]:
        assert bx0 >= rx0 + 50
        assert bx1 <= rx1 - 48, f"Single-line credit bullet overflowed receipt margin: {bx1} > {rx1 - 48}"


def test_live_moving_video_in_bookend_polaroids_with_180_rotation(tmp_path: Path) -> None:
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    # Build a fast 0.55s 30fps synthetic clip with top=red, bottom=blue, and a moving bright white shuttle bar
    clip_mp4 = tmp_path / "moving_clip.mp4"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1848C8:s=320x180:r=30:d=0.55,drawbox=x=0:y=0:w=320:h=90:color=0xD82828:t=fill",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=96x90:r=30:d=0.55",
            "-filter_complex",
            "[0:v][1:v]overlay=x='12+t*360':y=45[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(clip_mp4),
            "-loglevel",
            "error",
        ],
        check=True,
    )

    canvas_png = tmp_path / "mini_canvas.png"
    Image.new("RGBA", (320, 180), (242, 236, 225, 255)).save(canvas_png, "PNG", compress_level=1)

    # Static image passed as Polaroid video clip must fail loudly
    still_jpg = tmp_path / "frozen.jpg"
    Image.new("RGB", (160, 90), (100, 120, 140)).save(still_jpg)
    with pytest.raises(ValueError, match="live moving video clip"):
        composite_intro_bookend_mp4(canvas_png, still_jpg, tmp_path / "bad.mp4", duration_s=0.5)

    # Composite both Intro & Outro with duration_s (0.75s) > clip_dur (0.55s) + near-EOF clip_start_s + 180° rotation
    intro_mp4 = tmp_path / "bookend_intro_probe.mp4"
    outro_mp4 = tmp_path / "bookend_outro_probe.mp4"
    composite_intro_bookend_mp4(
        canvas_png,
        clip_mp4,
        intro_mp4,
        duration_s=0.75,
        clip_start_s=0.45,
        spec={"intro_clip_rotation_deg": 180.0},
    )
    composite_outro_bookend_mp4(
        canvas_png,
        clip_mp4,
        outro_mp4,
        duration_s=0.75,
        clip_start_s=0.45,
        spec={"outro_clip_rotation_deg": 180.0},
    )

    intro_motion = measure_bookend_polaroid_motion(intro_mp4, kind="intro", sample_times_s=(0.08, 0.42))
    outro_motion = measure_bookend_polaroid_motion(outro_mp4, kind="outro", sample_times_s=(0.08, 0.42))
    assert intro_motion > 2.0, f"Intro Polaroid window froze! pixel diff={intro_motion}"
    assert outro_motion > 2.0, f"Outro Polaroid window froze! pixel diff={outro_motion}"

    # Verify 180° rotation flipped top=red / bottom=blue so top of Polaroid window is now blue-dominant (B > R)
    frame_bmp = tmp_path / "intro_f0.bmp"
    subprocess.run(
        [ffmpeg_bin, "-y", "-ss", "0.05", "-i", str(intro_mp4), "-frames:v", "1", str(frame_bmp), "-loglevel", "error"],
        check=True,
    )
    with Image.open(frame_bmp) as fim:
        rgb = fim.convert("RGB")
        # Intro Polaroid top-interior vs bottom-interior at 320x180 scale (center_xy=(222, 85), vw=150, vh=84)
        top_px = rgb.getpixel((165, 56))
        bot_px = rgb.getpixel((165, 108))
        assert top_px[2] > top_px[0] + 40, f"Expected 180°-rotated blue top half inside Polaroid, got {top_px}"
        assert bot_px[0] > bot_px[2] + 40, f"Expected 180°-rotated red bottom half inside Polaroid, got {bot_px}"


def test_map_shaded_topo_fallback_and_generous_pin_inset_padding(tmp_path: Path) -> None:
    empty_tiles = tmp_path / "offline_empty_tile_cache"
    empty_tiles.mkdir()

    # 1. Corner Map Widget: offline shaded relief + generous 52px pin inset + zero mid-word label chop
    gpx_pts = [
        {"lat": 33.8305, "lon": -116.5480, "ele": 145.0, "ele_ft": 476, "dist_mi": 0.0, "dist_km": 0.0},
        {"lat": 33.8120, "lon": -116.5120, "ele": 118.0, "ele_ft": 387, "dist_mi": 14.2, "dist_km": 22.8},
    ]
    corner_png = tmp_path / "corner_map_offline.png"
    c_meta = render_corner_map_widget(
        gpx_pts,
        1,
        "The Raven Colony Overlook & Whitewater Wash",
        corner_png,
        cache_dir=empty_tiles,
        return_layout_meta=True,
    )
    assert isinstance(c_meta, dict)
    assert "The Raven Col" != c_meta["scene_text"], "Corner map scene label must never chop mid-word!"
    mx1, my1, mx2, my2 = c_meta["viewport_box"]
    for px, py in (c_meta["start_xy"], c_meta["target_xy"]):
        assert mx1 + 48 <= px <= mx2 - 48, f"Corner map pin X too close to border: {px} vs {[mx1, mx2]}"
        assert my1 + 48 <= py <= my2 - 48, f"Corner map pin Y too close to border: {py} vs {[my1, my2]}"

    with Image.open(corner_png) as cim:
        interior = cim.convert("RGB").crop((mx1 + 30, my1 + 30, mx2 - 30, my2 - 30))
        stddev = sum(ImageStat.Stat(interior).stddev) / 3.0
        assert stddev > 4.0, f"Expected shaded topographic relief fallback (not flat blank beige), stddev={stddev}"

    # 2. Intro Bookend Map: offline shaded relief + generous pin & label-pill inset inside neatline
    i_meta = render_intro_canvas_4k(
        {
            "place_name": "PALM SPRINGS",
            "route_subtitle": "WHITEWATER LEVEE -> CV LINK",
            "waypoints": [[33.8305, -116.5480, 145.0], [33.8220, -116.5300, 132.0], [33.8120, -116.5120, 118.0]],
            "elevation_ft": 420,
            "start_label": "START: SUNRISE PARK",
            "turnaround_label": "RAVEN SPRINT & CV LINK LOOP (29.2 MPH)",
            "map_cache_dir": str(empty_tiles),
            "allow_network_fetch": False,
        },
        None,
        return_layout_meta=True,
    )
    assert isinstance(i_meta, dict)
    mw, mh = i_meta["map_w"], i_meta["map_h"]
    for px, py in (i_meta["start_px"], i_meta["summit_px"]):
        assert 96 <= px <= mw - 96
        assert 96 <= py <= mh - 96
    for pill_box in (i_meta["start_pill_box"], i_meta["summit_pill_box"]):
        assert pill_box[0] >= 40 and pill_box[1] >= 40
        assert pill_box[2] <= mw - 40 and pill_box[3] <= mh - 40
    iim = i_meta["canvas"]
    assert iim is not None and iim.size == (3840, 2160)
    mb0, mb1, mb2, mb3 = i_meta["map_box"]
    b_std = sum(ImageStat.Stat(iim.convert("RGB").crop((mb0 + 60, mb1 + 180, mb2 - 60, mb3 - 180))).stddev) / 3.0
    assert b_std > 4.0, f"Expected shaded relief on offline intro basemap, got stddev={b_std}"


def test_split_screen_per_panel_corner_labels_4k_rgba_and_multicam_lab(tmp_path: Path) -> None:
    assert DEFAULT_SPLIT_LEFT_LABEL == "HB · LOCKED"
    assert DEFAULT_SPLIT_RIGHT_LABEL == "WIDE · LEAN"

    split_png = tmp_path / "split_labels_4k.png"
    meta = render_split_screen_labels_png(split_png, return_layout_meta=True)
    assert isinstance(meta, dict)
    lx1, ly1, lx2, ly2 = meta["left_box"]
    rx1, ry1, rx2, ry2 = meta["right_box"]
    assert 64 <= lx1 < lx2 < 1900
    assert 1940 < rx1 < rx2 <= 3776
    assert 340 <= ly1 < ly2 <= 520 and 340 <= ry1 < ry2 <= 520

    with Image.open(split_png) as sim:
        assert sim.size == (3840, 2160)
        assert sim.mode == "RGBA"
        # Video field centers stay 100% transparent
        assert sim.getpixel((960, 1080))[3] == 0
        assert sim.getpixel((2880, 1080))[3] == 0
        # Left and right corner pill interiors are crisp high-contrast opaque
        assert sim.getpixel(((lx1 + lx2) // 2, (ly1 + ly2) // 2))[3] >= 210
        assert sim.getpixel(((rx1 + rx2) // 2, (ry1 + ry2) // 2))[3] >= 210

    lab_png = tmp_path / "lab_hud_4k.png"
    render_lab_overlay_png(
        lab_png,
        exp_tag="LAB 01",
        exp_title="HORIZONBALANCING vs ROCKSTEADY WIDE",
        left_cam="ACTION 5 PRO (HB)",
        left_spec="4K30 · HorizonBalancing ±45°",
        right_cam="ACTION 5 PRO (WIDE)",
        right_spec="4K30 · RockSteady Wide",
        active_audio_side="left",
        active_audio_label="DJI MIC MINI",
        bottom_note="Split-screen stabilization comparison",
        left_corner_label="HB · LOCKED",
        right_corner_label="WIDE · LEAN",
    )
    with Image.open(lab_png) as lim:
        assert lim.size == (3840, 2160)
        assert lim.getpixel((180, 380))[3] >= 210
        assert lim.getpixel((2100, 380))[3] >= 210


def test_v33_whisper_prompt_hallucination_purge_and_gpx_grade_clamp() -> None:
    from agvs_core.motion_graphics import _extract_climb_series
    from agvs_core.vintage_cards import _is_whisper_hallucination

    assert _is_whisper_hallucination("Взрыв.")
    assert _is_whisper_hallucination("Аплодисменты.")
    assert _is_whisper_hallucination("Майорка-болталка, гулялка-болта, гулялка-болта.")
    assert _is_whisper_hallucination("45 миль, 1,700 кольории.")
    assert not _is_whisper_hallucination("Новое место, как на Майорке!")

    cleaned = ensure_foreign_speech_v3_cards(
        [
            {
                "kind": "translation_subtitle",
                "file": "sub_cut12_same_spot.png",
                "start_s": 100.4,
                "dur_s": 8.0,
                "spoken_lang": "en",
                "spoken": "And I am here, same spot, Indian Canyons!",
                "russian": "Ну вот я и здесь — то самое место, Индиан-Каньонс!",
            },
            {
                "kind": "translation_subtitle",
                "file": "sub_auto_cut12_1215_ru.png",
                "start_s": 108.5,
                "dur_s": 3.1,
                "spoken_lang": "ru",
                "spoken": "Взрыв.",
                "english": "Взрыв.",
            },
            {
                "kind": "translation_subtitle",
                "file": "sub_auto_cut36_4087_ru.png",
                "start_s": 389.9,
                "dur_s": 8.5,
                "spoken_lang": "ru",
                "spoken": "Майорка-болталка, гулялка-болта, гулялка-болта.",
                "english": "Mallorca chat, party chat, party chat.",
            },
            {
                "kind": "translation_subtitle",
                "file": "sub_auto_cut44_4679_ru.png",
                "start_s": 449.1,
                "dur_s": 8.5,
                "spoken_lang": "ru",
                "spoken": "45 миль, 1,700 кольории.",
                "english": "45 miles, 1,700 calories.",
            },
        ],
        [{"cut_num": 12, "source": "DJI_0007.MP4", "src_in": 44.6, "dur": 9.4, "a1_gain": -60.0}],
        edition="en",
        run_whisper=False,
    )
    assert [o["file"] for o in cleaned] == ["sub_cut12_same_spot.png"]

    # Clamp 1-second -141% GPS derivative spikes in animated_climb_profile
    gpx_pts = [
        {"ele_m": 200.0, "grad_pct": 5.2, "dist_km": 10.0},
        {"ele_m": 202.0, "grad_pct": -141.0, "dist_km": 10.02},
        {"ele_m": 215.0, "grad_pct": 48.5, "dist_km": 10.25},
        {"ele_m": 240.0, "grad_pct": 7.4, "dist_km": 10.60},
    ]
    series = _extract_climb_series({"start_idx": 0, "end_idx": 3}, gpx_pts, n_samples=16)
    assert min(series["grad"]) >= -25.0
    assert max(series["grad"]) <= 30.0
