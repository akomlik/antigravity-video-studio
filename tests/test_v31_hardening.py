"""v3.1 Hardening, Spec-Reconciliation & Release-Guardrail unit tests (`< 2.0s`, `0` network calls)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agvs_core.config import (
    assert_no_private_residence_pii,
    find_private_residence_pii_leaks,
    redact_private_residence_pii,
)
from agvs_core.schemas.publishing import (
    MobileTitleLengthViolationError,
    PlainHumanStorytellingViolationError,
    assert_plain_human_storytelling,
)
from agvs_core.timeline_builder import (
    TICKS_PER_SEC,
    build_fcproj_document,
    build_project_timeline,
    check_article_xx_plain_human_timeline_preflight,
    should_pillarbox_still_cut,
)
from agvs_core.youtube_pub import (
    generate_project_youtube_metadata,
    metadata_cli_main,
    sanitize_yt_description,
    sanitize_yt_numeric_hashtags,
    upload_cli_main,
)


# ---------------------------------------------------------------------------
# 1. Universal Residence Unit-Number & `#373` Hashtag Guard
# ---------------------------------------------------------------------------
def test_private_residence_pii_blocks_streets_and_all_unit_designators() -> None:
    blocked_samples = [
        "Rolling out from Doyle St in San Jose",
        "Home base on Doyle Street",
        "Casa de Oro №373 winter base",
        "Casa de Oro #373 balcony",
        "casa de oro 373 courtyard",
        "Back to #373 for borscht",
        "Квартира №373",
        "Staying at Apt 12B / Apt. #42",
        "Apartment 205 view",
        "Unit #373 upstairs",
        "Suite 400 or Ste. #8",
    ]
    for sample in blocked_samples:
        assert find_private_residence_pii_leaks(sample), f"Expected PII hit for: {sample!r}"
        with pytest.raises(ValueError, match="Privacy Law Violation"):
            assert_no_private_residence_pii(sample, context="unit_test")

    allowed_samples = [
        "West San Jose morning rollout",
        "Climbing through Little Tuscany onto W. Panorama Rd",
        "Descending W. Mariscal Rd in Palm Springs",
        "Passing the Casa de Oro Entrance Sign on Palm Canyon",
    ]
    for allowed in allowed_samples:
        assert find_private_residence_pii_leaks(allowed) == []
        assert_no_private_residence_pii(allowed, context="unit_test")


def test_yt_description_sanitizer_eliminates_numeric_pound_hashtags() -> None:
    raw_desc = (
        "Rolling out of Casa de Oro №373 (#373) for Andreas Climb #1 and Shot (#1 & #2)!\n"
        "Watch companion clip: https://youtu.be/9W2bew1JSrU\n"
        "#PalmSprings #4K #CVLink #RoadCycling"
    )
    cleaned = sanitize_yt_description(raw_desc)
    assert "#373" not in cleaned
    assert "№373" not in cleaned
    assert "373" not in cleaned
    assert "Andreas Climb No. 1" in cleaned
    assert "(No. 1 & No. 2)" in cleaned
    # Real topic hashtags and 4K tag remain intact
    assert "#PalmSprings" in cleaned
    assert "#4K" in cleaned
    assert "#CVLink" in cleaned
    assert sanitize_yt_numeric_hashtags("Attempt #1 at summit") == "Attempt No. 1 at summit"
    assert "373" not in redact_private_residence_pii("Welcome back to Casa de Oro #373!")


def test_pii_preflight_fires_in_timeline_metadata_and_upload(tmp_path: Path) -> None:
    proj_dir = tmp_path / "2026" / "2026-12-03_PII_Test"
    proj_dir.mkdir(parents=True)
    spec = {
        "project_name": proj_dir.name,
        "bgm_track": "03_Audio_Library/01_Curated_BGM/04_Warm_Social_And_Retro/085bpm_WarmChillhop_Snails_Creatormix.mp3",
        "bookends": {"enabled": False},
        "cuts": [{"cut_num": 1, "source": "clip.mp4", "dur": 4.0, "desc": "Balcony at Casa de Oro #373"}],
    }
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValueError, match="Privacy Law Violation"):
        build_project_timeline(proj_dir, open_gui=False)

    # generate_project_youtube_metadata pre-flight
    proj_yt = tmp_path / "2026" / "2026-12-04_YT_PII"
    proj_yt.mkdir(parents=True)
    (proj_yt / "Storyboard.md").write_text(
        "# Storyboard\n* **Primary:** `Sunny Desert Loop | Palm Springs`\n\n"
        "### Narrative Summary\nStarting from Casa de Oro №373 into Little Tuscany.\n",
        encoding="utf-8",
    )
    fake_mp4 = tmp_path / "video.mp4"
    fake_mp4.write_bytes(b"\x00" * 128)
    with pytest.raises(ValueError, match="Privacy Law Violation"):
        generate_project_youtube_metadata(proj_yt, fake_mp4)

    # upload_cli_main pre-flight
    meta_p = proj_yt / "youtube_metadata.json"
    meta_p.write_text(
        json.dumps(
            {
                "project_name": proj_yt.name,
                "video_file": str(fake_mp4),
                "title": "Sunny Desert Loop | Palm Springs",
                "description": "Finished at Unit #373 after 40 miles.",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Privacy Law Violation"):
        upload_cli_main(["--metadata", str(meta_p), "--privacy", "unlisted"])


# ---------------------------------------------------------------------------
# 2. Article XX (Plain-Human Storytelling) & `<= 65`-Char Mobile Title Law
# ---------------------------------------------------------------------------
def test_plain_human_storytelling_rejects_cryptic_fit_jargon() -> None:
    bad_phrases = [
        ("22 ms HRV Morning Check", "chapter[1]"),
        ("HRV dropped overnight", "vo_cue"),
        ("Highway 74 (-7 Perf Condition)", "chapter[3]"),
        ("Performance Condition -7 on the climb", "badge.subtitle"),
        ("Garmin Performance Condition plunged to minus seven", "narration_scripts[en][cue03]"),
        ("Firstbeat Stamina 42% -> 11%", "badge.detail"),
        ("179 TSS desert loop", "title"),
        ("Hard ride at IF: 0.84", "description"),
        ("Threshold block IF = 0.91", "vo_cue"),
    ]
    for text, field in bad_phrases:
        with pytest.raises(PlainHumanStorytellingViolationError) as exc_info:
            assert_plain_human_storytelling(text, field_name=field)
        msg = str(exc_info.value)
        assert "morning fatigue" in msg and "heavy legs" in msg and "empty tank" in msg

    good_phrases = [
        "Morning Fatigue & Heavy Legs on Highway 74",
        "Running on an empty tank three miles up the climb",
        "If everything goes according to plan, we climb to 1,026 ft",
    ]
    for ok in good_phrases:
        assert assert_plain_human_storytelling(ok, field_name="clean") == ok


def test_article_xx_and_65_char_mobile_title_gates_across_timeline_and_youtube(tmp_path: Path) -> None:
    proj = tmp_path / "2026" / "2026-12-03_Title_Gate"
    proj.mkdir(parents=True)
    for th in ("thumbnail.jpg", "thumbnail_ua.jpg", "thumbnail_ru.jpg"):
        (proj / th).write_bytes(b"\xff\xd8\xff\xd9")
    fake_mp4 = tmp_path / "ride.mp4"
    fake_mp4.write_bytes(b"\x00" * 128)

    # 1. V2 badge and narration_scripts.json pre-flight in timeline_builder
    with pytest.raises(PlainHumanStorytellingViolationError):
        check_article_xx_plain_human_timeline_preflight(
            proj,
            {"overlays": [{"kind": "character_badge", "title": "HWY 74", "subtitle": "Perf Condition -7"}]},
        )
    with pytest.raises(PlainHumanStorytellingViolationError):
        check_article_xx_plain_human_timeline_preflight(
            proj,
            {"overlays": []},
            narration_scripts_disk={"en": {"cue01": "Woke up with 22 ms HRV this morning."}},
        )

    # 2. > 65-char title rejected in generate_youtube_metadata unless --allow-long-title is passed
    long_title = "Why I Cut My Highway 74 Climb Short — Palm Springs Desert Reality Check & Car-Free CV Link Rescue"
    assert len(long_title) == 97
    (proj / "Storyboard.md").write_text(
        f"# Storyboard\n* **Primary:** `{long_title}`\n* **Title RU:** `Короткий заголовок | Палм-Спрингс`\n",
        encoding="utf-8",
    )
    with pytest.raises(MobileTitleLengthViolationError, match="65-char ceiling"):
        metadata_cli_main(["--project-dir", str(proj), "--mp4", str(fake_mp4), "--thumb-mode", "preserve"])

    # Passing --allow-long-title explicitly allows metadata generation
    assert metadata_cli_main(
        ["--project-dir", str(proj), "--mp4", str(fake_mp4), "--thumb-mode", "preserve", "--allow-long-title"]
    ) == 0

    # 3. upload_cli_main rejects > 65-char YouTube title, > 52-char Strava title, and Article XX chapter jargon
    meta_p = proj / "youtube_metadata.json"
    with pytest.raises(MobileTitleLengthViolationError, match="65-char ceiling"):
        upload_cli_main(["--metadata", str(meta_p), "--privacy", "unlisted"])

    # Fix YouTube title to <= 65 chars, but inject > 52-char Strava title
    meta_data = json.loads(meta_p.read_text(encoding="utf-8"))
    meta_data["title"] = "Cutting Highway 74 Short & CV Link Rescue | Palm Springs"
    meta_data["facebook_promo"]["strava"]["ride_title"] = (
        "Cutting My Highway 74 Mountain Climb Short Before Finding CV Link"
    )
    meta_p.write_text(json.dumps(meta_data), encoding="utf-8")
    with pytest.raises(MobileTitleLengthViolationError, match="52-char ceiling"):
        upload_cli_main(["--metadata", str(meta_p), "--privacy", "unlisted"])

    # Fix Strava title, inject cryptic 00:00 chapter jargon -> PlainHumanStorytellingViolationError
    meta_data["facebook_promo"]["strava"]["ride_title"] = "Cutting Highway 74 Short & CV Link Rescue"
    meta_data["chapters"] = [{"start_sec": 0.0, "timecode": "00:00", "title": "22 ms HRV & -7 Perf Condition"}]
    meta_p.write_text(json.dumps(meta_data), encoding="utf-8")
    with pytest.raises(PlainHumanStorytellingViolationError):
        upload_cli_main(["--metadata", str(meta_p), "--privacy", "unlisted"])


# ---------------------------------------------------------------------------
# 3. Article IV.2 Full-Bleed Stills Law (`agvs_core/timeline_builder.py`)
# ---------------------------------------------------------------------------
def test_article_iv2_full_bleed_stills_vs_static_chart_pillarbox(tmp_path: Path) -> None:
    from PIL import Image

    raw_dir = tmp_path / "raw"
    overlays_dir = tmp_path / "overlays"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, overlays_dir, proj_dir):
        d.mkdir()
    (raw_dir / "bgm.mp3").write_bytes(b"\x00" * 256)

    photo_specs = [
        ("photo_4x3.jpg", (400, 300)),       # 4:3
        ("photo_3x2.jpg", (450, 300)),       # 3:2
        ("photo_16x10.jpg", (480, 300)),     # 16:10
        ("photo_16x9.jpg", (480, 270)),      # 16:9
        ("portrait_3x4.jpg", (300, 400)),    # 3:4 portrait
    ]
    for fname, sz in photo_specs:
        Image.new("RGB", sz, (120, 140, 160)).save(raw_dir / fname, "JPEG")
        assert should_pillarbox_still_cut({"is_still": True, "framing": "blur_pillarbox"}, fname, sz[0], sz[1]) is False

    # Non-16:9 static chart and explicit blur_pillarbox_strict ARE allowed to pillarbox
    Image.new("RGB", (400, 500), (240, 240, 240)).save(raw_dir / "xert-fitness-signature.jpg", "JPEG")
    Image.new("RGB", (300, 400), (200, 180, 160)).save(raw_dir / "strict_vertical_doc.jpg", "JPEG")
    assert should_pillarbox_still_cut({"is_still": True}, "xert-fitness-signature.jpg", 400, 500) is True
    assert should_pillarbox_still_cut({"is_still": True, "framing": "blur_pillarbox_strict"}, "strict_vertical_doc.jpg", 300, 400) is True

    cuts = [
        {"cut_num": i + 1, "source": fname, "is_still": True, "dur": 4.5, "framing": "blur_pillarbox"}
        for i, (fname, _) in enumerate(photo_specs)
    ] + [
        {"cut_num": 6, "source": "xert-fitness-signature.jpg", "is_still": True, "dur": 4.5},
        {"cut_num": 7, "source": "strict_vertical_doc.jpg", "is_still": True, "dur": 4.5, "framing": "blur_pillarbox_strict"},
    ]

    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        bgm_track=raw_dir / "bgm.mp3",
        cuts_spec=cuts,
        expanded_overlays=[],
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[],
        duration_lookup=lambda _p: 30.0,
    )
    seq = doc["project"]["items"][str(doc["view"]["active_sequence"])]["kind"]["Sequence"]
    v1_items = seq["video_tracks"][0]["items"]

    # First 5 cuts (all photographic aspect ratios including 3:4 portrait) MUST be full-bleed (no pillarbox_*.jpg)
    # with 5-knot still_choreography keyframes and >= 1.5s landing hold
    for idx, (fname, (sw, sh)) in enumerate(photo_specs):
        it = v1_items[idx]
        assert it["name"] == fname
        assert "pillarbox_" not in it["name"]
        mot = next(e for e in it["effects"] if e["effect"] == "motion")
        pos_kfs = mot["params"]["position"]["keyframes"]
        scl_kfs = mot["params"]["scale"]["keyframes"]
        assert len(pos_kfs) == 5
        # Verify >= 1.5s steady landing hold at end of cut
        hold_s = (pos_kfs[-1]["time"] - pos_kfs[3]["time"]) / TICKS_PER_SEC
        assert hold_s >= 1.48
        assert pos_kfs[3]["value"]["Vec2"] == pos_kfs[-1]["value"]["Vec2"]
        # Verify edge-to-edge full-bleed coverage in 3840x2160
        for pkf, skf in zip(pos_kfs, scl_kfs):
            k = skf["value"]["Float"] / 100.0
            assert sw * k >= 3840 - 0.5 and sh * k >= 2160 - 0.5

    # Cuts 6 & 7 (static chart + blur_pillarbox_strict) DO route to pillarbox_*.jpg
    assert v1_items[5]["name"] == "pillarbox_xert-fitness-signature.jpg"
    assert v1_items[6]["name"] == "pillarbox_strict_vertical_doc.jpg"


# ---------------------------------------------------------------------------
# 4. Unified `A2` Music Ducking Constants (`agvs_core/audio_dsp.py`, `timeline_builder.py`, `README.md`)
# ---------------------------------------------------------------------------
def test_unified_a2_bgm_ducking_constants_and_spec_override(tmp_path: Path) -> None:
    import inspect

    from agvs_core.audio_dsp import (
        BGM_DUCK_RAMP_S,
        DEFAULT_BGM_DUCK_DB,
        DEFAULT_BGM_RIDING_DB,
        MAX_BGM_DUCKED_LUFS,
        MAX_BGM_RIDING_LUFS,
        build_bgm_ducking_volume_expr,
        calculate_bgm_gains,
    )
    from agvs_core.timeline_builder import make_bgm_ducking_effects, resolve_spec_bgm_duck_db

    assert DEFAULT_BGM_RIDING_DB == -17.2
    assert MAX_BGM_RIDING_LUFS == -15.5
    assert DEFAULT_BGM_DUCK_DB == 11.5
    assert MAX_BGM_DUCKED_LUFS == -27.5
    assert BGM_DUCK_RAMP_S == 0.35

    # Verify default parameter parity across audio_dsp and timeline_builder
    sig_calc = inspect.signature(calculate_bgm_gains)
    assert sig_calc.parameters["base_riding_db"].default == DEFAULT_BGM_RIDING_DB
    assert sig_calc.parameters["duck_amount_db"].default == DEFAULT_BGM_DUCK_DB
    assert sig_calc.parameters["max_riding_lufs"].default == MAX_BGM_RIDING_LUFS
    assert sig_calc.parameters["max_ducked_lufs"].default == MAX_BGM_DUCKED_LUFS

    sig_expr = inspect.signature(build_bgm_ducking_volume_expr)
    assert sig_expr.parameters["duck_db"].default == DEFAULT_BGM_DUCK_DB
    assert sig_expr.parameters["ramp_s"].default == BGM_DUCK_RAMP_S

    sig_fc = inspect.signature(make_bgm_ducking_effects)
    assert sig_fc.parameters["duck_db"].default == DEFAULT_BGM_DUCK_DB
    assert sig_fc.parameters["ramp_s"].default == BGM_DUCK_RAMP_S

    # Default make_bgm_ducking_effects ducks to -11.5 dB (not -14.0 dB)
    effs = make_bgm_ducking_effects(0.0, 12.0, [(3.0, 7.0)])
    kfs = effs[0]["params"]["level"]["keyframes"]
    min_kf = min(kf["value"]["Float"] for kf in kfs)
    assert min_kf == pytest.approx(-11.5, abs=0.05)

    # Verify timeline_spec.audio_mix.bgm_duck_db override resolution & build_fcproj_document wiring
    assert resolve_spec_bgm_duck_db({}) is None
    assert resolve_spec_bgm_duck_db({"audio_mix": {"bgm_duck_db": 9.2}}) == pytest.approx(9.2)

    raw_dir = tmp_path / "raw"
    overlays_dir = tmp_path / "ov"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, overlays_dir, proj_dir):
        d.mkdir()
    (raw_dir / "clip.mp4").write_bytes(b"\x00" * 128)
    (raw_dir / "bgm.mp3").write_bytes(b"\x00" * 128)
    (proj_dir / "voiceover_en_cue01_paced.wav").write_bytes(b"\x00" * 128)

    doc_custom = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        bgm_track=raw_dir / "bgm.mp3",
        cuts_spec=[{"cut_num": 1, "source": "clip.mp4", "dur": 10.0}],
        expanded_overlays=[],
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[{"id": "cue01", "start_s": 2.0}],
        dimension_lookup=lambda _p, _s: (3840, 2160),
        duration_lookup=lambda p: 3.5 if "voiceover" in p.name else 20.0,
        bgm_duck_db_override=9.2,
    )
    seq = doc_custom["project"]["items"][str(doc_custom["view"]["active_sequence"])]["kind"]["Sequence"]
    a2_kfs = seq["audio_tracks"][1]["items"][0]["effects"][0]["params"]["level"]["keyframes"]
    post_intro_vals = [kf["value"]["Float"] for kf in a2_kfs if kf["time"] >= TICKS_PER_SEC]
    assert min(post_intro_vals) == pytest.approx(-9.2, abs=0.05)

    # Verify README.md reflects 11.5 dB keyframed ducking to ~ -27.5 LUFS (no stale 6.0-7.5 dB text)
    readme_txt = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert "11.5 dB" in readme_txt and "-27.5 LUFS" in readme_txt
    assert "6.0–7.5 dB" not in readme_txt and "6.0-7.5 dB" not in readme_txt



