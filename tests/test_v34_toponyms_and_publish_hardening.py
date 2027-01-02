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


