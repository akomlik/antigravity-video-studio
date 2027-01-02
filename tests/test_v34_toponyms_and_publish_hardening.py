"""Fast offline unit tests (`0` network calls) for AGVS v3.4 Audience Toponym Storytelling & Publish Hardening."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agvs_core.flickr_pub import extract_project_metadata
from agvs_core.qa_critic import run_deterministic_qa_audit
from agvs_core.schemas.publishing import (
    RuToponymStorytellingViolationError,
    YoutubeMetadataSpec,
    assert_clean_ru_toponyms,
    find_ru_toponym_violations,
    format_toponym_glossary_ru,
    inject_toponym_glossary_ru,
)
from agvs_core.vintage_cards import render_declarative_overlays, resolve_dual_anchor_ru_card_lines
from agvs_core.voice_profile import apply_tts_phonetics
from agvs_core.youtube_pub import build_facebook_promo, parse_storyboard_toponym_glossary_ru


def test_strategy_a_dual_anchor_ru_landmark_and_pointer_cards(tmp_path: Path) -> None:
    # 1. Explicit Dual-Anchor spec preserves Latin street/venue anchor on Line 1 & idiomatic Russian on Line 2
    l1, l2 = resolve_dual_anchor_ru_card_lines(
        {
            "title": "PALM CANYON · INDIAN CANYONS",
            "subtitle": "Agua Caliente Reservation Descent",
            "title_ru": "PALM CANYON · INDIAN CANYONS",
            "subtitle_ru": "Пальмовое ущелье в Индейских каньонах",
        }
    )
    assert l1 == "PALM CANYON · INDIAN CANYONS"
    assert l2 == "Пальмовое ущелье в Индейских каньонах"

    # 2. If `title_ru` mistakenly hid the real Latin sign with pure Cyrillic, promote `title` to Line 1
    l1_gym, l2_gym = resolve_dual_anchor_ru_card_lines(
        {
            "title": "STEEL GYM · PALM SPRINGS",
            "subtitle": "22 Years of New Year's Zumba",
            "title_ru": "«Стальной зал»",
            "subtitle_ru": "22 года новогодней зумбы",
        }
    )
    assert l1_gym == "STEEL GYM · PALM SPRINGS"
    assert l2_gym == "«Стальной зал» · 22 года новогодней зумбы"

    # 3. Reverse Soviet-style calque `фитнес-клуб «Стальной» (Steel Gym)` splits cleanly into Dual-Anchor lines
    l1_calque, l2_calque = resolve_dual_anchor_ru_card_lines(
        {
            "title": "STEEL GYM · PALM SPRINGS",
            "subtitle": "Morning Zumba Tradition",
            "title_ru": "Фитнес-клуб «Стальной» (Steel Gym)",
        }
    )
    assert l1_calque == "STEEL GYM · PALM SPRINGS"
    assert "«Стальной»" in l2_calque

    # 4. Render both `landmark_badge` (vector + PNG) and `pointer_callout` (`out_png_ru`)
    ov_spec = [
        {
            "kind": "landmark_badge",
            "file": "badge_bakery.png",
            "start_s": 5.0,
            "dur_s": 3.5,
            "position": "bottom_left",
            "title": "FORN CAN RAFEL",
            "subtitle": "Village Bakery in Búger",
            "subtitle_ru": "Деревенская пекарня «У Рафеля»",
        },
        {
            "kind": "pointer_callout",
            "file": "ptr_canyon.png",
            "start_s": 12.0,
            "dur_s": 3.5,
            "position": "top_left",
            "target_xy": [0.64, 0.42],
            "title": "PALM CANYON · INDIAN CANYONS",
            "subtitle": "Desert Fan-Palm Gorge",
            "title_ru": "Пальмовое ущелье в Индейских каньонах",
        },
    ]
    vec_dir = tmp_path / "ov_vec"
    res_vec = render_declarative_overlays(
        ov_spec,
        vec_dir,
        canvas_size=(960, 540),
        overlay_render_mode="vector_graphics",
    )
    vg_ru = res_vec["ru"][0]["vector_graphic"]
    assert vg_ru["title"] == "FORN CAN RAFEL"
    assert vg_ru["subtitle"] == "Деревенская пекарня «У Рафеля»"
    assert (vec_dir / "ptr_canyon_ru.png").exists()

    png_dir = tmp_path / "ov_png"
    render_declarative_overlays(
        ov_spec,
        png_dir,
        canvas_size=(960, 540),
        overlay_render_mode="png",
    )
    assert (png_dir / "badge_bakery_ru.png").exists()
    assert (png_dir / "ptr_canyon_ru.png").exists()


def test_strategy_b_storytellers_micro_bridge_and_mallorqui_tts_phonetics_intact() -> None:
    # All 4 Storyteller's Micro-Bridge prose categories pass with 0 violations
    clean_examples = [
        "Спускаемся в Пальмовый каньон в Индейских каньонах и выходим к Оазису Тысячи Пальм.",
        "Впереди бухта Полумесяца в Хаф-Мун-Бэй и перевал Са-Баталья — буквально «Перевал Битвы».",
        "Утро в Палм-Спрингс — оазисе пальмовых источников посреди пустыни.",
        "Катим через солнечную долину Саннивейла в Лос-Гатос — наш «Кошачий городок» у подножия гор.",
        "Проезжаем Маунтин-Вью — отсюда и правда как на ладони виден весь горный хребет, а дальше через Редвуд-Сити, у склонов с вековыми секвойями.",
        "В легендарном зале Steel Gym — за таким «стальным» названием ждёшь суровых качков, а тут танцует весь город!",
        "Останавливаемся в пекарне Can Rafel — «У Рафеля» — рядом с базой Pro Cycle Hire.",
    ]
    for sample in clean_examples:
        assert find_ru_toponym_violations(sample) == []
        assert assert_clean_ru_toponyms(sample) == sample

    # Mallorquí/Spanish yeísmo & TTS brand stress rules remain intact in `voice_profile.py`
    ru_tts = apply_tts_phonetics(
        "Выезжаем из Порт-де-Пойенса через Алькудию с Garmin и Strava на паэлью.",
        "ru",
    )
    assert "Пой енс" in ru_tts
    assert "Га\u0301рмин" in ru_tts
    assert "Стра\u0301ва" in ru_tts
    assert "Альку\u0301дь" in ru_tts
    en_tts = apply_tts_phonetics("Climbing from Pollença and Alcúdia through Sóller, Lluc, Valldemossa, and Búger.", "en")
    assert "Poyensa" in en_tts
    assert "Al KOO dya" in en_tts
    assert "Soyer" in en_tts
    assert "Yook" in en_tts
    assert "Valdemossa" in en_tts
    assert "Boo-zhe" in en_tts


def test_strategy_c_glossary_footer_and_p1_toponym_violation_guard(tmp_path: Path) -> None:
    # 1. Parenthetical calques, Soviet venue brackets, coined city nouns, and dead landforms are flagged
    bad_cases = [
        ("Палм-Спрингс («Пальмовые источники»): утренняя прогулка", "parenthetical_dictionary_calque"),
        ("История популярного фитнес-клуба «Стальной» (Steel Gym) в пустыне.", "soviet_venue_replacement_bracket"),
        ("Проезжаем через Горновидово и Краснолесье к Соборограду.", "coined_synthetic_city_calque"),
        ("Сворачиваем в Палм-Кэньон, Индиан-Кэньонс и Таузанд-Палмс.", "dead_phonetic_landform_translit"),
    ]
    for bad_txt, expected_kind in bad_cases:
        found = find_ru_toponym_violations(bad_txt, field_name="test_ru")
        assert any(v["kind"] == expected_kind for v in found), f"Expected {expected_kind} on {bad_txt!r}, got {found}"
        with pytest.raises(RuToponymStorytellingViolationError):
            assert_clean_ru_toponyms(bad_txt, field_name="test_ru")

    # 2. Storyboard Section 5 `toponym_glossary_ru` parsing + YouTube/Flickr footer rendering
    sb_text = """# Storyboard
## 5. Production & YouTube Publishing Spec
```yaml
toponym_glossary_ru:
  - "Palm Springs — оазис пальмовых источников"
  - "Indian Canyons — Индейские каньоны"
  - "Steel Gym — «Стальной зал»"
```
"""
    parsed_glossary = parse_storyboard_toponym_glossary_ru(sb_text)
    assert parsed_glossary == [
        "Palm Springs — оазис пальмовых источников",
        "Indian Canyons — Индейские каньоны",
        "Steel Gym — «Стальной зал»",
    ]
    expected_line = (
        "📍 Места и маршрут: Palm Springs — оазис пальмовых источников · "
        "Indian Canyons — Индейские каньоны · Steel Gym — «Стальной зал»"
    )
    assert format_toponym_glossary_ru(parsed_glossary) == expected_line

    ru_desc = inject_toponym_glossary_ru("Утро в Палм-Спрингс.\n\n#ПалмСпрингс #Зумба", parsed_glossary)
    assert expected_line in ru_desc
    assert ru_desc.index(expected_line) < ru_desc.index("#ПалмСпрингс")
    # Idempotent re-injection
    assert inject_toponym_glossary_ru(ru_desc, parsed_glossary).count("📍 Места и маршрут:") == 1
    # Glossary line itself does not trigger false-positive prose violation
    assert find_ru_toponym_violations(ru_desc) == []

    proj_dir = tmp_path / "2026-12-22_Nina_Zumba"
    proj_dir.mkdir()
    meta_payload = {
        "project_name": proj_dir.name,
        "video_file": "2026-12-22_Nina_Zumba.mp4",
        "title": "22 Years of Zumba Joy at Steel Gym | Palm Springs",
        "title_ru": "22 года новогодней зумбы в Steel Gym | Палм-Спрингс",
        "description": "Morning Zumba celebration in Palm Springs.",
        "toponym_glossary_ru": parsed_glossary,
        "localizations": {
            "ru": {
                "title": "22 года новогодней зумбы в Steel Gym | Палм-Спрингс",
                "description": "Праздничное утро в зале Steel Gym.\n\n#ПалмСпрингс #Зумба",
            }
        },
        "strava_publishing": "skip",
    }
    spec_model = YoutubeMetadataSpec.model_validate(meta_payload)
    assert spec_model.toponym_glossary_ru == parsed_glossary
    (proj_dir / "youtube_metadata.json").write_text(json.dumps(meta_payload, ensure_ascii=False), encoding="utf-8")

    flickr_meta = extract_project_metadata(proj_dir, edition="ru")
    assert expected_line in flickr_meta["description"]
    promo = build_facebook_promo(proj_dir, meta_payload, live_url="https://youtu.be/0t0pOmF9Sp4")
    assert expected_line in promo["flickr"]["description"]

    # 3. Deterministic QA Critic flags `toponym_parenthetical_calque_or_dead_translit` (`P1`)
    (proj_dir / "narration_scripts.json").write_text(
        json.dumps({"ru": {"part1": "Утро в Палм-Спрингс («Пальмовые источники») и поездка в Палм-Кэньон."}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (proj_dir / "timeline_spec.json").write_text(
        json.dumps({"cuts": [], "overlays": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    defects = run_deterministic_qa_audit(proj_dir, run_media_probes=False)
    assert any(
        d.severity == "P1" and d.defect_type == "toponym_parenthetical_calque_or_dead_translit"
        for d in defects
    )


def test_edge1040_walk_stop_hysteresis_enforced_in_auto_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import agvs_core.vintage_cards as vc
    from agvs_core.telemetry_gpx import should_show_telemetry_hud

    # 1. Direct unit checks (even if caller passes `speed_threshold_mph=2.0`, hysteresis runs unless `disable_hysteresis=True`)
    assert (
        should_show_telemetry_hud(
            "DJI_0001.MP4",
            rolling_speed_mph=2.4,
            rolling_power_w=0.0,
            grade_pct=0.5,
            mode="auto",
            speed_threshold_mph=2.0,
        )
        is False
    )
    assert (
        should_show_telemetry_hud(
            "DJI_0001.MP4",
            rolling_speed_mph=2.5,
            rolling_power_w=110.0,
            grade_pct=4.2,
            mode="auto",
            speed_threshold_mph=2.0,
        )
        is True
    )
    assert (
        should_show_telemetry_hud(
            "DJI_0001.MP4",
            rolling_speed_mph=2.4,
            rolling_power_w=0.0,
            grade_pct=0.5,
            mode="auto",
            speed_threshold_mph=2.0,
            disable_hysteresis=True,
        )
        is True
    )

    # 2. End-to-end `render_declarative_overlays(..., hud_theme="edge1040", hud_mode="auto")` verification
    import datetime as dt

    raw_dir = tmp_path / "raw_ride"
    raw_dir.mkdir()
    clip_p = raw_dir / "DJI_0001.MP4"
    clip_p.write_bytes(b"stub")
    gpx_p = raw_dir / "ride.gpx"
    gpx_p.write_text("<gpx/>", encoding="utf-8")
    t0 = dt.datetime(2026, 12, 22, 18, 0, 0, tzinfo=dt.timezone.utc)
    (raw_dir / "project_manifest.json").write_text(
        json.dumps(
            {
                "media_inventory": [
                    {"filename": "DJI_0001.MP4", "creation_time_utc": t0.isoformat()},
                ]
            }
        ),
        encoding="utf-8",
    )

    fake_pts = [
        {"time": t0 + dt.timedelta(seconds=0), "lat": 33.8, "lon": -116.5, "ele": 150.0, "spd_mph": 2.4, "pwr": 0.0, "grad_pct": 0.5, "xert_mpa_w": 900.0},
        {"time": t0 + dt.timedelta(seconds=1), "lat": 33.8002, "lon": -116.5, "ele": 151.0, "spd_mph": 2.5, "pwr": 110.0, "grad_pct": 4.2, "xert_mpa_w": 900.0},
    ]
    monkeypatch.setattr(vc, "select_primary_ride_gpx", lambda _rd: (gpx_p, []))
    monkeypatch.setattr(vc, "load_gpx_stream", lambda _gp: list(fake_pts))

    rendered = render_declarative_overlays(
        [],
        tmp_path / "ov_hud",
        raw_dir=raw_dir,
        skip_render=True,
        cuts_spec=[{"source": "DJI_0001.MP4", "src_in": 0.0, "dur": 2.0}],
        hud_mode="auto",
        hud_theme="edge1040",
    )
    v4_starts = [round(float(it["start_s"]), 2) for it in rendered["en"] if it.get("track") == "V4"]
    # Second 0 (`2.4 mph, 0 W, 0.5%` walk-stop) is suppressed; Second 1 (`2.5 mph, 110 W, 4.2%` steep grind) is active!
    assert v4_starts == [1.0]


def test_decouple_fcproj_caption_chapters_and_isolate_cross_locale_hashtags(tmp_path: Path) -> None:
    from agvs_core.schemas.publishing import EditorialChaptersViolationError
    from agvs_core.youtube_pub import (
        TICKS_PER_SEC,
        assert_clean_editorial_chapters,
        build_editorial_chapters,
        extract_cues_and_chapters_from_fcproj,
        sanitize_yt_description,
        strip_inline_cross_locale_hashtags,
    )

    # 1. `extract_cues_and_chapters_from_fcproj` never leaks 20+ `.fcproj` `caption_tracks` VO lines into chapters
    proj = tmp_path / "2026-12-22_CV_Link_Tailwind"
    proj.mkdir()
    fcproj = proj / f"{proj.name}.fcproj"
    captions = [
        {
            "start": int(i * 11 * TICKS_PER_SEC),
            "duration": int(3.5 * TICKS_PER_SEC),
            "text": f"I'm rolling down the levee at {20 + i} mph in this crazy tailwind sentence {i}.",
        }
        for i in range(22)
    ]
    fcproj.write_text(
        json.dumps(
            {
                "view": {"active_sequence": 98},
                "project": {
                    "items": {
                        "98": {
                            "kind": {
                                "Sequence": {
                                    "caption_tracks": [{"captions": captions}],
                                    "audio_tracks": [],
                                }
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    cues_only, chapters_empty, _ = extract_cues_and_chapters_from_fcproj(fcproj)
    assert len(cues_only) == 22
    assert chapters_empty == []

    # 2. Explicit `timeline_spec.json -> chapters` or `Storyboard.md` scene headers build clean >=25s, <=54-char chapters with numerals
    (proj / "Storyboard.md").write_text(
        "# Storyboard\n"
        "### Scene 01: Desert Rollout & AI Coach Bet (`00:00`)\n"
        "### Scene 02: Too Close Micro Beat (`00:12`)\n"
        "### Scene 03: Thirty-Five MPH Rifles Tailwind Chute (`00:45`)\n"
        "### Scene 04: Twenty-Two Years of Desert Lore (`01:30`)\n"
        "### Scene 05: Palm Springs Oasis Finish (`02:15`)\n",
        encoding="utf-8",
    )
    _, built_ch, _ = extract_cues_and_chapters_from_fcproj(fcproj)
    assert built_ch == [
        (0.0, "Desert Rollout & AI Coach Bet"),
        (45.0, "35 MPH Rifles Tailwind Chute"),
        (90.0, "22 Years of Desert Lore"),
        (135.0, "Palm Springs Oasis Finish"),
    ]
    assert_clean_editorial_chapters(built_ch, release_tier="main_feature")

    # 3. `assert_clean_editorial_chapters` rejects first-person transcript leaks & lab labels on `main_feature`
    with pytest.raises(EditorialChaptersViolationError, match="First-Person Transcript"):
        assert_clean_editorial_chapters([(0.0, "I'm rolling out onto the path today")], release_tier="main_feature")
    for lab_lbl in ("HorizonBalancing Test", "Benchtop QS Proof", "1 Click = C1"):
        with pytest.raises(EditorialChaptersViolationError, match="Engineering-Lab"):
            assert_clean_editorial_chapters([(0.0, lab_lbl)], release_tier="main_feature")
        # Allowed when `release_tier == "lab_exercise"`
        assert_clean_editorial_chapters([(0.0, lab_lbl)], release_tier="lab_exercise")

    assert build_editorial_chapters(
        spec_data={"chapters": [{"start_s": 0.0, "label": "Fourteen Percent Stone Wall"}]}
    ) == [(0.0, "14% Stone Wall")]

    # 4. Primary-locale hashtag isolation strips Cyrillic/Spanish hashtags from inline blocks while keeping URL `#slug` & EN footer
    raw_primary_desc = (
        "🗺️ Interactive Map, Street View & Synced Video: https://akomlik.github.io/antigravity-video-studio/ride-map/#2026-12-10_Indian_Canyon\n"
        "Chasing a PR up Andreas Hill in Indian Canyons.\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🇺🇦 УКРАЇНСЬКОЮ\n"
        "Рекорд на Андреас-Гілл в Індіанських каньйонах.\n\n"
        "🗺️ Інтерактивна карта: https://akomlik.github.io/antigravity-video-studio/ride-map/#2026-12-10_Indian_Canyon\n"
        "#ПалмСпрінгс #Каліфорнія #Велоспорт\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🌐 ПО-РУССКИ\n"
        "Рекорд на подъёме Андреас-Хилл в Индейских каньонах.\n\n"
        "#ПалмСпрингс #Калифорния #Велоспорт\n\n"
        "#PalmSprings #IndianCanyons #CoachellaValley #RoadCycling"
    )
    isolated = strip_inline_cross_locale_hashtags(raw_primary_desc, primary_lang="en")
    assert "#Велоспорт" not in isolated
    assert "#ПалмСпрінгс" not in isolated
    assert "#ПалмСпрингс" not in isolated
    assert "ride-map/#2026-12-10_Indian_Canyon" in isolated
    assert isolated.rstrip().endswith("#PalmSprings #IndianCanyons #CoachellaValley #RoadCycling")
    assert "#Велоспорт" not in sanitize_yt_description(raw_primary_desc)


def test_cross_lane_24h_global_cooldown_live_hydration_and_option_ab_defaults(tmp_path: Path) -> None:
    import datetime as dt
    from unittest.mock import MagicMock

    from agvs_core.director_cockpit import CockpitSpec, default_platform_columns, infer_audience_publishing_mode
    from agvs_core.release_pacing import (
        ReleaseCadenceChallengeError,
        check_public_release_cadence,
        compute_next_fifo_slot_utc,
        hydrate_public_release_ledger,
        load_release_queue,
        parse_utc_iso,
        run_due_release_queue,
        save_public_release_ledger,
        save_release_queue,
    )
    from agvs_core.schemas.publishing import YoutubeMetadataSpec, check_directors_cut_title_warnings

    # 1. Live YouTube uploads hydration (`maxResults=12`) under `fcntl.flock`, resolving project slug from catalog
    cat_root = tmp_path / "04_Project_Catalog"
    proj_cat = cat_root / "2026" / "2026-12-22_Nina_Zumba"
    proj_cat.mkdir(parents=True)
    (proj_cat / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "project_name": "2026-12-22_Nina_Zumba",
                "published_video_id": "0t0pOmF9Sp4",
                "edition_urls": {"ru": "https://youtu.be/y8O_Gp3ofJU"},
                "privacy_status": "unlisted",
                "release_tier": "main_feature",
            }
        ),
        encoding="utf-8",
    )
    mock_yt = MagicMock()
    mock_yt.channels().list().execute.return_value = {
        "items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU_MOCK_12"}}}]
    }
    mock_yt.playlistItems().list.return_value.execute.return_value = {
        "items": [{"contentDetails": {"videoId": "y8O_Gp3ofJU"}}]
    }
    mock_yt.videos().list().execute.return_value = {
        "items": [
            {
                "id": "y8O_Gp3ofJU",
                "status": {"privacyStatus": "public"},
                "snippet": {"publishedAt": "2027-01-01T17:00:00Z", "defaultAudioLanguage": "ru", "title": "Zumba RU"},
            }
        ]
    }
    ledger_p = tmp_path / "ledger.json"
    hydrated = hydrate_public_release_ledger(
        catalog_root=cat_root,
        youtube=mock_yt,
        ledger_path=ledger_p,
        persist=True,
    )
    mock_yt.playlistItems().list.assert_called_with(part="contentDetails", playlistId="UU_MOCK_12", maxResults=12)
    assert len(hydrated) == 1
    assert hydrated[0]["video_id"] == "y8O_Gp3ofJU"
    assert hydrated[0]["project_name"] == "2026-12-22_Nina_Zumba"
    assert hydrated[0]["lang"] == "ru"

    # 2. Global >= 24h Cross-Movie Cooldown blocks unrelated EN vs RU flips within < 24h while allowing Option B siblings (+18h)
    t0 = dt.datetime(2027, 1, 1, 17, 0, tzinfo=dt.timezone.utc)
    save_public_release_ledger(
        [
            {
                "video_id": "-68OoYwbY_M",
                "project_name": "2026-12-28_Sky_Valley_Tailwind",
                "lang": "en",
                "release_tier": "main_feature",
                "went_public_at_utc": "2027-01-01T17:00:00Z",
            }
        ],
        ledger_path=ledger_p,
    )
    # Unrelated RU movie 2 minutes (or 18 hours) after EN movie -> BLOCKED (< 24h Global Cross-Movie Cooldown!)
    with pytest.raises(ReleaseCadenceChallengeError, match="Global Cross-Movie Cooldown"):
        check_public_release_cadence(
            project_name="2026-12-22_Nina_Zumba",
            lang="ru",
            release_tier="main_feature",
            target_privacy="public",
            now_utc=t0 + dt.timedelta(hours=18),
            ledger_path=ledger_p,
        )
    # Same-project Option B RU sibling at +18h -> ALLOWED!
    check_public_release_cadence(
        project_name="2026-12-28_Sky_Valley_Tailwind",
        lang="ru",
        release_tier="main_feature",
        target_privacy="public",
        now_utc=t0 + dt.timedelta(hours=18),
        ledger_path=ledger_p,
    )
    # Slot allocator advances unrelated RU movie >= 24h after EN movie
    unrelated_slot = compute_next_fifo_slot_utc(
        project_name="2026-12-22_Nina_Zumba",
        lang="ru",
        now_utc=t0,
        ledger_path=ledger_p,
        snap_daytime=False,
    )
    assert (unrelated_slot - t0).total_seconds() >= 24.0 * 3600.0

    # Same-tick daemon `run`: EN flips, unrelated RU on the exact same tick is deferred >= 24h!
    queue_p = tmp_path / "queue.json"
    save_public_release_ledger([], ledger_path=ledger_p)
    save_release_queue(
        [
            {
                "fifo_seq": 1,
                "priority": "normal",
                "video_id": "-68OoYwbY_M",
                "project_name": "2026-12-28_Sky_Valley_Tailwind",
                "lang": "en",
                "release_tier": "main_feature",
                "publish_after_utc": "2027-01-01T17:00:00Z",
                "status": "pending",
            },
            {
                "fifo_seq": 2,
                "priority": "normal",
                "video_id": "y8O_Gp3ofJU",
                "project_name": "2026-12-22_Nina_Zumba",
                "lang": "ru",
                "release_tier": "main_feature",
                "publish_after_utc": "2027-01-01T17:01:00Z",
                "status": "pending",
            },
        ],
        queue_path=queue_p,
    )
    flipped_ids: list[str] = []
    run_res = run_due_release_queue(
        now_utc=t0 + dt.timedelta(minutes=2),
        queue_path=queue_p,
        ledger_path=ledger_p,
        flip_fn=lambda vid: flipped_ids.append(vid),
        check_unreleased_folders=False,
    )
    assert flipped_ids == ["-68OoYwbY_M"]
    assert len(run_res["deferred"]) == 1 and run_res["deferred"][0]["video_id"] == "y8O_Gp3ofJU"
    rem_q = [it for it in load_release_queue(queue_p) if it.get("status") == "pending"]
    assert (parse_utc_iso(rem_q[0]["publish_after_utc"]) - (t0 + dt.timedelta(minutes=2))).total_seconds() >= 24.0 * 3600.0

    # 3. Audience-matched Option A (athletic workout) vs Option B (couples/Zumba/architecture/travelogue) Cockpit defaults
    assert infer_audience_publishing_mode(project_name="2026-12-22_CV_Link_Tailwind", title="35 MPH Tailwind PR") == "option_a"
    assert infer_audience_publishing_mode(project_name="2026-12-22_Nina_Zumba", title="22 Years of Zumba at Steel Gym") == "option_b"
    assert infer_audience_publishing_mode(project_name="2026-12-24_Mid_Century_Architecture", title="Palm Springs Modernism") == "option_b"

    workout_spec = CockpitSpec(project_name="2026-12-22_CV_Link_Tailwind", title="35 MPH Tailwind Workout")
    w_cols = {c.platform_id: c for c in workout_spec.platforms}
    assert (w_cols["youtube_en"].enabled, w_cols["youtube_ru"].enabled, w_cols["flickr"].enabled) == (True, False, True)

    story_spec = CockpitSpec(project_name="2026-12-22_Nina_Zumba", title="22 Years of Zumba Joy at Steel Gym")
    s_cols = {c.platform_id: c for c in story_spec.platforms}
    # Option B: Dual 4K YouTube EN + RU enabled; Flickr _RU present as explicit opt-in toggle (disabled by default)
    assert (s_cols["youtube_en"].enabled, s_cols["youtube_ru"].enabled, s_cols["flickr"].enabled) == (True, True, False)
    assert s_cols["flickr"].audio_track == "ru"
    assert s_cols["flickr"].max_size_mb == 980
    opt_in_cols = {c.platform_id: c for c in default_platform_columns(publishing_mode="option_b", enable_flickr_on_option_b=True)}
    assert opt_in_cols["flickr"].enabled is True

    # 4. Warn if `(Режиссёрская версия)` / `Director's Cut` consumes mobile title chars without a separate short public cut
    with pytest.warns(UserWarning, match="Mobile Title Budget Warning"):
        YoutubeMetadataSpec.model_validate(
            {
                "project_name": "2026-12-10_Solo_Ride",
                "video_file": "ride.mp4",
                "title": "Indian Canyons Climb (Director's Cut) | Palm Springs",
                "title_ru": "Индейские каньоны (Режиссёрская версия) | Палм-Спрингс",
                "description": "Ride description.",
            }
        )
    # Suppressed when a separate theatrical/short public cut exists
    assert (
        check_directors_cut_title_warnings(
            {
                "project_name": "2026-12-10_Indian_Canyon_Directors_Cut",
                "title": "Indian Canyons (Director's Cut)",
                "has_separate_short_cut": True,
            },
            emit_warning=False,
        )
        == []
    )


def test_spatial_400m_home_privacy_geofence_across_all_4_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime as dt
    import xml.etree.ElementTree as ET

    from agvs_core.athlete_zones import _map_original_idx_to_privacy_trimmed, render_edge1040_course_map_frame
    from agvs_core.bookends import render_intro_canvas_4k
    from agvs_core.config import _parse_home_geofence_payload, get_home_privacy_geofences, get_studio_root
    from agvs_core.ride_combiner import write_combined_gpx
    from agvs_core.ride_map import build_ride_map_payload_from_points
    from agvs_core.ride_map_backfill import assert_payload_home_privacy_clean
    from agvs_core.telemetry_gpx import haversine_m, trim_gpx_privacy_endpoints

    # 0. Verify ZERO hardcoded permanent home coordinates remain in Git (`agvs_core/` & `tests/`)
    root = get_studio_root()
    legacy_sym = "_PERMANENT_HOME_" + "PRIVACY_CENTERS"
    legacy_lat_str = "37." + "3072"
    for py_p in list((root / "agvs_core").rglob("*.py")) + list((root / "tests").rglob("*.py")):
        txt = py_p.read_text(encoding="utf-8")
        assert legacy_sym not in txt, f"Hardcoded symbol {legacy_sym} found in {py_p}"
        assert legacy_lat_str not in txt, f"Hardcoded coordinate found in {py_p}"

    # 1. Load synthetic 400m home geofence from untracked JSON file (default radius_m = 400.0 when omitted)
    gf_file = tmp_path / "home_geofence.json"
    mock_home_lat, mock_home_lon = 37.3500, -122.0500
    gf_file.write_text(json.dumps({"lat": mock_home_lat, "lon": mock_home_lon}), encoding="utf-8")
    monkeypatch.delenv("AGVS_HOME_GEOFENCE", raising=False)
    monkeypatch.setenv("AGVS_HOME_GEOFENCE_FILE", str(gf_file))
    fences = get_home_privacy_geofences()
    assert fences == [(mock_home_lat, mock_home_lon, 400.0)]
    # `op item get --fields credential --reveal` wraps comma-separated strings in CSV double quotes
    assert _parse_home_geofence_payload(f'"{mock_home_lat},{mock_home_lon},400.0"') == [
        (mock_home_lat, mock_home_lon, 400.0)
    ]

    # Build a synthetic out-and-back loop starting & ending right inside the 400m geofence
    t0 = dt.datetime(2027, 1, 2, 17, 0, tzinfo=dt.timezone.utc)
    pts: list[dict] = []
    cum_m = 0.0
    for i in range(61):
        frac = 1.0 - abs(i - 30) / 30.0
        la = mock_home_lat + frac * 0.030  # up to ~3.3 km away
        lo = mock_home_lon - frac * 0.020
        if i > 0:
            cum_m += haversine_m(pts[-1]["lat"], pts[-1]["lon"], la, lo)
        pts.append(
            {
                "lat": la,
                "lon": lo,
                "ele": 60.0 + frac * 180.0,
                "ele_m": 60.0 + frac * 180.0,
                "utc": t0 + dt.timedelta(seconds=i * 20),
                "dist_m": cum_m,
                "dist_km": cum_m / 1000.0,
                "dist_mi": cum_m / 1609.344,
                "speed_mps": 8.0,
                "power": 185,
            }
        )
    true_total_mi = round(cum_m / 1609.344, 2)

    clipped = trim_gpx_privacy_endpoints(pts)
    assert len(clipped) < len(pts)
    assert all(haversine_m(p["lat"], p["lon"], mock_home_lat, mock_home_lon) >= 400.0 for p in clipped)

    # Surface 1: `agvs-ride-map` / `ride_map_backfill` trims track while preserving true total distance!
    payload = build_ride_map_payload_from_points(pts, title="West SJ Morning Loop")
    assert payload is not None
    assert payload["mi"] == pytest.approx(true_total_mi, abs=0.05)
    assert_payload_home_privacy_clean(payload, "2027-01-02_West_SJ_Loop")

    # Surface 2: `agvs-combine-rides` public GPX trims `<trkpt>` & home lap pins while preserving lap distance
    out_gpx = tmp_path / "combined.gpx"
    bundle = {
        "records": pts,
        "laps": [
            {
                "start_lat": mock_home_lat,
                "start_lon": mock_home_lon,
                "end_lat": mock_home_lat,
                "end_lon": mock_home_lon,
                "start_time_utc": t0,
                "end_time_utc": t0 + dt.timedelta(seconds=1200),
                "timer_time_s": 1200.0,
                "distance_m": cum_m,
                "avg_speed_mps": 8.0,
                "max_speed_mps": 11.5,
                "avg_power_w": 185,
                "max_power_w": 420,
                "lap_trigger": "manual",
            }
        ],
        "start_time_utc": t0,
        "title": "West SJ Split Ride",
    }
    write_combined_gpx(bundle, out_gpx)
    gpx_xml = out_gpx.read_text(encoding="utf-8")
    assert "<gpxdata:startPoint" not in gpx_xml
    assert "<gpxdata:endPoint" not in gpx_xml
    assert f"<gpxdata:distance>{cum_m:.2f}</gpxdata:distance>" in gpx_xml
    root_el = ET.fromstring(gpx_xml)
    for trkpt in root_el.iter("{http://www.topografix.com/GPX/1/1}trkpt"):
        assert haversine_m(float(trkpt.attrib["lat"]), float(trkpt.attrib["lon"]), mock_home_lat, mock_home_lon) >= 400.0

    # Surface 3: `V3` Edge-1040 `animated_course_map` trims polyline while rendering full distance header
    safe_map_pts, idx_map = _map_original_idx_to_privacy_trimmed(pts)
    assert len(safe_map_pts) == len(clipped)
    assert idx_map[0] == 0 and idx_map[-1] == len(safe_map_pts) - 1
    frame_im = render_edge1040_course_map_frame(
        canvas_size=(960, 540),
        gpx_points=pts,
        cur_idx_float=30.0,
        scene_label="Saratoga Ave",
        is_metric=False,
        allow_network_fetch=False,
    )
    assert frame_im.size == (960, 540)

    # Surface 4: `bookends.py` masks start pin to `START: WEST SAN JOSE` / `СТАРТ: ЗАПАДНЫЙ САН-ХОСЕ` & preserves distance
    bk_en = render_intro_canvas_4k(
        {
            "place_name": "SILICON VALLEY",
            "route_subtitle": "WEST SAN JOSE -> SARATOGA",
            "short_title": "WINTER FOOTHILLS SPIN",
            "distance_mi": 28.4,
            "elevation_ft": 1420,
            "waypoints": [(p["lat"], p["lon"], p["ele"]) for p in pts],
            "allow_network_fetch": False,
        },
        out_png=None,
        return_layout_meta=True,
    )
    assert bk_en["home_start_masked"] is True
    assert bk_en["start_label_rendered"] == "START: WEST SAN JOSE"
    assert bk_en["plotted_points_count"] == len(clipped)
    assert "28.4 MI" in bk_en["ticket_line_rendered"]

    bk_ru = render_intro_canvas_4k(
        {
            "lang": "ru",
            "place_name": "КРЕМНИЕВАЯ ДОЛИНА",
            "route_subtitle": "ЗАПАДНЫЙ САН-ХОСЕ -> САРАТОГА",
            "short_title": "ЗИМНИЙ ВЫЕЗД В ПРЕДГОРЬЯ",
            "distance_mi": 28.4,
            "elevation_ft": 1420,
            "waypoints": [(p["lat"], p["lon"], p["ele"]) for p in pts],
            "allow_network_fetch": False,
        },
        out_png=None,
        return_layout_meta=True,
    )
    assert bk_ru["start_label_rendered"] == "СТАРТ: ЗАПАДНЫЙ САН-ХОСЕ"
    assert "45.7 КМ" in bk_ru["ticket_line_rendered"]


def test_multi_bike_cockpit_profiles_and_v340_lockstep_version_bump(tmp_path: Path) -> None:
    import tomllib

    import agvs_core
    from agvs_core.config import (
        STUDIO_ROOT,
        get_bike_cockpit_profiles,
        load_config,
        resolve_project_bike_cockpit_profile,
    )
    from agvs_core.qa_critic import _build_cold_eyes_critic_prompt, run_deterministic_qa_audit

    # 1. Multi-bike cockpit profiles (`emonda_slr9_cestbon83`, `domane_slr9_panmout`, `madone7_panmout`)
    profiles = get_bike_cockpit_profiles()
    assert profiles["emonda_slr9_cestbon83"]["calibrated"] is True
    assert profiles["domane_slr9_panmout"]["calibrated"] is False
    assert profiles["madone7_panmout"]["calibrated"] is False

    assert resolve_project_bike_cockpit_profile({"bookends": {"steed_credit": "2021 Trek Émonda SLR 9 Di2"}})[0] == "emonda_slr9_cestbon83"
    assert resolve_project_bike_cockpit_profile({"bookends": {"steed_credit": "Trek Domane SLR 9 (Bay Area Winter)"}})[0] == "domane_slr9_panmout"
    assert resolve_project_bike_cockpit_profile({"bike_profile": "madone7_panmout"})[0] == "madone7_panmout"
    assert resolve_project_bike_cockpit_profile({"bookends": {"steed_credit": ""}}) is None

    # 2. First-ride `P1` `uncalibrated_bike_cockpit_clearance_check` on uncalibrated Domane / Madone 7
    proj = tmp_path / "2027-01-04_Domane_Bay_Area_Ride"
    proj.mkdir()
    base_spec = {
        "primary_language": "en",
        "cuts": [{"cut_num": 1, "source": "DJI_0001.MP4", "src_in": 0.0, "dur": 6.0}],
        "bookends": {"enabled": False, "steed_credit": "Trek Domane SLR 9"},
        "overlays": [],
        "vo_cues": [],
        "bgm_tracks": [],
    }
    (proj / "timeline_spec.json").write_text(json.dumps(base_spec), encoding="utf-8")
    defects_domane = run_deterministic_qa_audit(proj, run_media_probes=False)
    assert any(
        d.severity == "P1" and d.defect_type == "uncalibrated_bike_cockpit_clearance_check"
        for d in defects_domane
    )
    prompt_txt = _build_cold_eyes_critic_prompt(
        proj.name,
        "en",
        [{"cut_num": 1, "start_s": 0.0, "end_s": 6.0, "dur": 6.0, "source": "DJI_0001.MP4"}],
        base_spec,
        project_dir=proj,
    )
    assert "UNCALIBRATED BIKE COCKPIT ALERT ('domane_slr9_panmout'" in prompt_txt

    # Suppressed once operator verifies clearance (`cockpit_clearance_verified: true`) or on calibrated Émonda
    verified_spec = dict(base_spec, cockpit_clearance_verified=True)
    (proj / "timeline_spec.json").write_text(json.dumps(verified_spec), encoding="utf-8")
    defects_verified = run_deterministic_qa_audit(proj, run_media_probes=False)
    assert not any(d.defect_type == "uncalibrated_bike_cockpit_clearance_check" for d in defects_verified)

    emonda_spec = dict(base_spec, bookends={"enabled": False, "steed_credit": "2021 Trek Émonda SLR 9 Di2"})
    (proj / "timeline_spec.json").write_text(json.dumps(emonda_spec), encoding="utf-8")
    defects_emonda = run_deterministic_qa_audit(proj, run_media_probes=False)
    assert not any(d.defect_type == "uncalibrated_bike_cockpit_clearance_check" for d in defects_emonda)

    # 3. Synced `lightroom_trip_folders` dates & all 10 `pyproject.toml` CLI entrypoints
    cfg = load_config()
    trip_by_folder = {t["folder"]: t for t in cfg["storage"]["lightroom_trip_folders"]}
    assert trip_by_folder["2026/2026-09-Mallorca"]["end_date"] == "2026-11-25"
    assert trip_by_folder["2026/2026-12-Palm_Springs"]["start_date"] == "2026-11-30"

    pyproj = tomllib.loads((STUDIO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected_scripts = {
        "agvs-restore",
        "agvs-release-queue",
        "agvs-hygiene",
        "agvs-semaphore",
        "agvs-token-profiler",
        "agvs-cockpit",
        "agvs-sync-titles",
        "agvs-ride-map",
        "agvs-combine-rides",
        "agvs-unison-vo",
    }
    assert set(pyproj["project"]["scripts"].keys()) == expected_scripts

    # 4. Article XXII.2 Lockstep `3.4.0` version bump across configs & docs
    studio_conf = json.loads((STUDIO_ROOT / "studio.conf").read_text(encoding="utf-8"))
    assert agvs_core.__version__ == "3.4.0"
    assert cfg["version"] == "3.4.0"
    assert studio_conf["version"] == "3.4.0"
    assert pyproj["project"]["version"] == "3.4.0"
    for doc_name in ("GEMINI.md", "editing_constitution.md", "README.md", "STUDIO_EVOLUTION_ROADMAP.md"):
        doc_txt = (STUDIO_ROOT / doc_name).read_text(encoding="utf-8")
        assert "3.4" in doc_txt, f"Expected v3.4 / 3.4.0 reference in {doc_name}"





