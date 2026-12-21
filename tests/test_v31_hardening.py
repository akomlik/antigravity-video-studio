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
    scrub_live_video_via_api,
    upload_cli_main,
)


@pytest.fixture(autouse=True)
def _isolate_strava_network_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero Strava API / Keychain subprocess lookups during fast v3.1 unit tests."""
    import agvs_core.strava_intel as si

    monkeypatch.setattr(si, "resolve_project_strava_activity", lambda *_a, **_kw: None)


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
    assert (
        redact_private_residence_pii("подъём W Panorama Hill, our Palm Springs base №373, The Willows Historic Inn")
        == "подъём W Panorama Hill, our Palm Springs base, The Willows Historic Inn"
    )
    assert (
        redact_private_residence_pii("And there's our place, unit 373, our car parked outside.")
        == "And there's our place, our car parked outside."
    )
    assert (
        redact_private_residence_pii("А вот и наш дом, 373-й. Машина стоит наша.")
        == "А вот и наш дом. Машина стоит наша."
    )
    assert (
        redact_private_residence_pii("А ось і наш дім, 373-й, наша машина стоїть.")
        == "А ось і наш дім, наша машина стоїть."
    )


def test_scrub_live_video_via_api_scrubs_descriptions_and_standard_captions() -> None:
    calls: dict[str, list] = {"video_updates": [], "updated_caps": []}

    class _Req:
        def __init__(self, fn):
            self._fn = fn

        def execute(self):
            return self._fn()

    class _FakeVideos:
        def list(self, **_kw):
            return _Req(
                lambda: {
                    "items": [
                        {
                            "id": "SnamsoPyXKk",
                            "snippet": {
                                "title": "First Ride with DJI Osmo Action 5 Pro & Mic Mini — Palm Springs Sunset Test (Wide vs Standard)",
                                "description": "подъём W Panorama Hill, our Palm Springs base №373, The Willows Historic Inn",
                                "tags": ["Palm Springs", "Casa de Oro #373"],
                            },
                            "localizations": {
                                "uk": {
                                    "title": "Перший тест DJI Osmo Action 5 Pro та Mic Mini — захід сонця в Палм-Спрінгс",
                                    "description": "підйом W Panorama Hill, our Palm Springs base №373, The Willows",
                                }
                            },
                        }
                    ]
                }
            )

        def update(self, **kw):
            return _Req(lambda: calls["video_updates"].append(kw) or kw["body"])

    class _FakeCaptions:
        def list(self, **_kw):
            return _Req(
                lambda: {
                    "items": [
                        {"id": "cap_en", "snippet": {"language": "en", "name": "English", "trackKind": "standard"}},
                        {"id": "cap_ru", "snippet": {"language": "ru", "name": "Русский", "trackKind": "standard"}},
                        {"id": "cap_asr", "snippet": {"language": "ru", "name": "", "trackKind": "asr"}},
                    ]
                }
            )

        def download(self, *, id: str, **_kw):
            payloads = {
                "cap_en": b"1\n00:01:45,000 --> 00:01:49,000\nAnd there's our place, unit 373, our car parked outside.\n",
                "cap_ru": "1\n00:01:45,000 --> 00:01:49,000\nА вот и наш дом, 373-й. Машина стоит наша.\n".encode("utf-8"),
            }
            return _Req(lambda: payloads[id])

        def update(self, *, body, media_body, **_kw):
            srt_content = Path(media_body._filename).read_text(encoding="utf-8")
            return _Req(lambda: calls["updated_caps"].append((body["id"], body["snippet"]["language"], srt_content)))

    class _FakeYT:
        def videos(self):
            return _FakeVideos()

        def captions(self):
            return _FakeCaptions()

    res = scrub_live_video_via_api("SnamsoPyXKk", youtube=_FakeYT(), compact_titles=True)
    assert len(res["snippet"]["title"]) <= 65
    assert "373" not in res["snippet"]["description"]
    assert "373" not in res["localizations"]["uk"]["description"]
    assert [c[0] for c in calls["updated_caps"]] == ["cap_en", "cap_ru"]
    for _cid, _lang, srt_txt in calls["updated_caps"]:
        assert "373" not in srt_txt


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


# ---------------------------------------------------------------------------
# 5. Rover Music Sync Wind Bandpass, Stream `0:a:0` Guard & Selective Global-Block Intercept
# ---------------------------------------------------------------------------
def test_rover_music_sync_excludes_dji_wav_maps_0a0_and_defaults_wind_bandpass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess as _sp

    import agvs_core.rover_music_sync as rms

    # 1. DJI_*_D.WAV raw body wind-clipped backup files are strictly excluded everywhere
    wav_backup = tmp_path / "DJI_20261203101500_0004_D.WAV"
    wav_backup.write_bytes(b"RIFF" + b"\x00" * 8192)
    assert rms.is_wind_clipped_dji_backup_wav(wav_backup) is True
    assert rms._is_eligible_video_cut({"cut_num": 1, "source": wav_backup.name}, None, scan_all_cameras=True) is False
    assert rms._extract_query_slice_wav(wav_backup, tmp_path / "never.wav", start_s=0.0) is False
    assert rms.identify_rover_clip_music(wav_backup) is None

    # 2. Verify ffmpeg invocation flags for DJI_*.MP4 (stream 0:a:0 + bandpass_wind=True),
    #    VIDEO_*.MP4 (bandpass_wind=True), and indoor IMG_*.MOV (bandpass_wind=False by default)
    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs):
        captured_cmds.append([str(c) for c in cmd])
        out_p = Path(cmd[-1])
        if out_p.suffix == ".wav":
            out_p.write_bytes(b"RIFF" + b"\x00" * 8192)
        return _sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(rms, "_probe_duration_s", lambda _p: 15.0)
    monkeypatch.setattr(rms.subprocess, "run", fake_run)
    monkeypatch.setattr(
        rms,
        "_recognize_wav_via_shazamio",
        lambda paths: [{"path": str(paths[0]), "matched": True, "title": "Highway Star", "artist": "Deep Purple", "offset_s": 12.4}],
    )

    dji_mp4 = tmp_path / "DJI_20261210112000_0012_D.MP4"
    dji_mp4.write_bytes(b"\x00" * 256)
    res_dji = rms.identify_rover_clip_music(dji_mp4, candidate_offsets_s=[0.0])
    assert res_dji is not None and res_dji["artist"] == "Deep Purple"
    assert len(captured_cmds) == 1
    dji_cmd = captured_cmds[0]
    assert "-map" in dji_cmd and dji_cmd[dji_cmd.index("-map") + 1] == "0:a:0"
    assert "-af" in dji_cmd and dji_cmd[dji_cmd.index("-af") + 1] == "highpass=f=240,lowpass=f=5500"

    captured_cmds.clear()
    rover_mp4 = tmp_path / "VIDEO_20261210_112500.MP4"
    rover_mp4.write_bytes(b"\x00" * 256)
    assert rms.identify_rover_clip_music(rover_mp4, candidate_offsets_s=[0.0]) is not None
    rover_cmd = captured_cmds[0]
    assert "-map" not in rover_cmd
    assert "-af" in rover_cmd and rover_cmd[rover_cmd.index("-af") + 1] == "highpass=f=240,lowpass=f=5500"

    captured_cmds.clear()
    iphone_mov = tmp_path / "IMG_4821.MOV"
    iphone_mov.write_bytes(b"\x00" * 256)
    assert rms.identify_rover_clip_music(iphone_mov, candidate_offsets_s=[0.0]) is not None
    assert "-af" not in captured_cmds[0]


def test_selective_global_block_and_reuse_intercept_preserves_benign_classic_rock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import agvs_core.rover_music_sync as rms
    from agvs_core.epidemic_sound import (
        CONTENT_ID_GLOBAL_BLOCK_ARTISTS,
        ContentIdGlobalBlockError,
        match_content_id_global_block_artist,
    )
    from agvs_core.timeline_builder import check_bgm_content_id_preflight

    expected_blocked = (
        "ac/dc", "acdc", "led zeppelin", "eagles", "don henley",
        "the beatles", "beatles", "pink floyd", "metallica", "prince",
    )
    assert CONTENT_ID_GLOBAL_BLOCK_ARTISTS == expected_blocked

    for blocked_sample in (
        "AC/DC",
        "personal_music/AC_DC/Ballbreaker/05 Dogs of War.mp3",
        "Led Zeppelin - Immigrant Song",
        "The Eagles",
        "Don Henley",
        "The Beatles",
        "Pink Floyd",
        "Metallica",
        "Prince - Purple Rain",
    ):
        assert match_content_id_global_block_artist(blocked_sample) is not None, blocked_sample

    for allowed_sample in (
        "Deep Purple - Highway Star",
        "personal_music/Deep Purple/Machine Head/01 Highway Star.mp3",
        "Princess of the Dawn",
        "03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/128bpm_Rock_PrinceOfSpeed_ES_Artist.mp3",
    ):
        assert match_content_id_global_block_artist(allowed_sample) is None, allowed_sample

    # Timeline pre-flight blocks global-block artists
    with pytest.raises(ContentIdGlobalBlockError):
        check_bgm_content_id_preflight(
            tmp_path / "2026-12-09_Test",
            {"bgm_track": "personal_music/AC_DC/The Razors Edge/01 Thunderstruck.mp3"},
        )

    # Set up fake studio_root with one prior project that used "Queen - Bicycle Race"
    prior_proj = tmp_path / "04_Project_Catalog" / "2026" / "2026-12-06_Prior"
    prior_proj.mkdir(parents=True)
    (prior_proj / "timeline_spec.json").write_text(
        json.dumps({"bgm_track": "personal_music/Queen/Jazz/04 Bicycle Race.mp3"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        rms,
        "search_personal_music_library",
        lambda query, artist="", **_kw: (
            [{"path": "personal_music/Deep Purple/Machine Head/01 Highway Star.mp3", "artist": "Deep Purple", "album": "Machine Head", "filename": "01 Highway Star.mp3"}]
            if "highway star" in query.lower()
            else (
                [{"path": "personal_music/Queen/Jazz/04 Bicycle Race.mp3", "artist": "Queen", "album": "Jazz", "filename": "04 Bicycle Race.mp3"}]
                if "bicycle race" in query.lower()
                else []
            )
        ),
    )

    es_queries: list[str] = []

    class FakeEpidemicClient:
        def search_similar_to_external_song(self, song_query: str, **_kwargs):
            es_queries.append(song_query)
            return (
                {"id": "spotify:123"},
                [{"id": "es-rec-999", "title": "Desert Riff", "artist": "Clandestyne", "bpm": 130, "mood": "Rock", "duration_s": 184.0}],
            )

        def download_recording(self, recording_id: str, **_kwargs):
            return {
                "epidemic_id": recording_id,
                "path": "03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/130bpm_Rock_DesertRiff_ES_Clandestyne.mp3",
            }

    fake_es = FakeEpidemicClient()

    # Case A: Benign unused classic rock (Deep Purple) -> NOT intercepted, clean studio track kept + 1-line reminder
    res_dp = rms.resolve_or_fetch_matched_bgm(
        title="Highway Star",
        artist="Deep Purple",
        studio_root=tmp_path,
        allow_download=False,
        epidemic_client=fake_es,
    )
    assert res_dp == "personal_music/Deep Purple/Machine Head/01 Highway Star.mp3"
    assert es_queries == []
    out_txt = capsys.readouterr().out
    assert "No impact" in out_txt and "unlisted" in out_txt

    # Case B: Globally blocking artist (AC/DC) -> intercepted via EpidemicSoundMCPClient
    res_acdc = rms.resolve_or_fetch_matched_bgm(
        title="Dogs of War",
        artist="AC/DC",
        studio_root=tmp_path,
        allow_download=True,
        epidemic_client=fake_es,
    )
    assert res_acdc == "03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/130bpm_Rock_DesertRiff_ES_Clandestyne.mp3"
    assert es_queries == ["AC/DC Dogs of War"]

    # Case C: Benign artist already used in a prior project (Queen - Bicycle Race) -> intercepted via EpidemicSoundMCPClient
    res_reused = rms.resolve_or_fetch_matched_bgm(
        title="Bicycle Race",
        artist="Queen",
        studio_root=tmp_path,
        allow_download=True,
        exclude_project="2026-12-14_New_Ride",
        epidemic_client=fake_es,
    )
    assert res_reused == "03_Audio_Library/01_Curated_BGM/03_Punchy_Climbs/130bpm_Rock_DesertRiff_ES_Clandestyne.mp3"
    assert es_queries[-1] == "Queen Bicycle Race"


# ---------------------------------------------------------------------------
# 6. Release Cadence Air-Traffic Control, `lab_exercise` Tier & `agvs-release-queue`
# ---------------------------------------------------------------------------
def test_release_cadence_challenge_guards_all_four_collisions_and_force_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime as dt

    from agvs_core.release_pacing import (
        LAB_EXERCISE_PLAYLIST_TITLE,
        ReleaseCadenceChallengeError,
        check_public_release_cadence,
        record_public_release,
    )

    ledger_p = tmp_path / "public_release_ledger.json"
    monkeypatch.setenv("AGVS_PUBLIC_RELEASE_LEDGER", str(ledger_p))

    t0 = dt.datetime(2026, 12, 12, 16, 0, 0, tzinfo=dt.timezone.utc)
    record_public_release(
        video_id="jx5A2EfDPsQ",
        project_name="2026-12-12_CV_Link_W_Nina",
        lang="en",
        release_tier="main_feature",
        went_public_at_utc=t0,
        ledger_path=ledger_p,
    )

    # (a) Same-Language Collision (< 36h): Part 2 EN 5 hours after Part 1 EN -> raises
    with pytest.raises(ReleaseCadenceChallengeError, match="Same-Language Collision"):
        check_public_release_cadence(
            project_name="2026-12-12_Ceviche_Dinner",
            lang="en",
            release_tier="main_feature",
            target_privacy="public",
            now_utc=t0 + dt.timedelta(hours=5),
            ledger_path=ledger_p,
        )

    # Same-Language after 86h (>= 84h / 3.5-day cadence) -> passes cleanly!
    check_public_release_cadence(
        project_name="2026-12-12_Ceviche_Dinner",
        lang="en",
        release_tier="main_feature",
        target_privacy="public",
        now_utc=t0 + dt.timedelta(hours=86),
        ledger_path=ledger_p,
    )

    # (b) Same-Project Option B Sibling Collision (< 12h): RU counterpart 4h after EN -> raises
    with pytest.raises(ReleaseCadenceChallengeError, match="Option B Sibling Collision"):
        check_public_release_cadence(
            project_name="2026-12-12_CV_Link_W_Nina",
            lang="ru",
            release_tier="main_feature",
            target_privacy="public",
            now_utc=t0 + dt.timedelta(hours=4),
            ledger_path=ledger_p,
        )

    # Option B RU counterpart staggered +18h after EN -> passes cleanly!
    t_ru = t0 + dt.timedelta(hours=18)
    check_public_release_cadence(
        project_name="2026-12-12_CV_Link_W_Nina",
        lang="ru",
        release_tier="main_feature",
        target_privacy="public",
        now_utc=t_ru,
        ledger_path=ledger_p,
    )
    record_public_release(
        video_id="-qa8BYfDWCM",
        project_name="2026-12-12_CV_Link_W_Nina",
        lang="ru",
        release_tier="main_feature",
        went_public_at_utc=t_ru,
        ledger_path=ledger_p,
    )

    # (c) Daily Cap Exceeded (> 1 EN + 1 RU in same 24h window): 3rd public flip (e.g. UA) at t0 + 20h -> raises
    with pytest.raises(ReleaseCadenceChallengeError, match="Daily Cap Exceeded"):
        check_public_release_cadence(
            project_name="2026-12-12_CV_Link_W_Nina",
            lang="ua",
            release_tier="main_feature",
            target_privacy="public",
            now_utc=t0 + dt.timedelta(hours=20),
            ledger_path=ledger_p,
        )

    # (d) Lab Leak: release_tier == "lab_exercise" set to public -> raises even 10 days later
    with pytest.raises(ReleaseCadenceChallengeError, match="Lab Leak"):
        check_public_release_cadence(
            project_name="2026-12-08_DJI_Remote_Test",
            lang="en",
            release_tier="lab_exercise",
            target_privacy="public",
            now_utc=t0 + dt.timedelta(days=10),
            ledger_path=ledger_p,
        )
    assert LAB_EXERCISE_PLAYLIST_TITLE == "AGVS Filmmaking & Gear Lab"

    # Explicit --force-immediate-public overrides
    check_public_release_cadence(
        project_name="2026-12-12_Ceviche_Dinner",
        lang="en",
        release_tier="main_feature",
        target_privacy="public",
        now_utc=t0 + dt.timedelta(hours=2),
        force_immediate_public=True,
        ledger_path=ledger_p,
    )


def test_lab_exercise_tier_playlist_strava_skip_and_drip_queue_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime as dt

    import agvs_core.release_pacing as rp
    import agvs_core.strava_intel as si
    import agvs_core.youtube_pub as yp
    from agvs_core.schemas import StoryboardTuningSpec, YoutubeMetadataSpec

    ledger_p = tmp_path / "ledger.json"
    queue_p = tmp_path / "queue.json"
    monkeypatch.setenv("AGVS_PUBLIC_RELEASE_LEDGER", str(ledger_p))
    monkeypatch.setenv("AGVS_RELEASE_QUEUE_FILE", str(queue_p))
    monkeypatch.setattr(rp, "hydrate_public_release_ledger", lambda **_kw: rp.load_public_release_ledger(ledger_p))
    monkeypatch.setattr(yp, "hydrate_public_release_ledger", lambda **_kw: rp.load_public_release_ledger(ledger_p))

    # 1. Storyboard Section 5 & generate_project_youtube_metadata wire release_tier == "lab_exercise"
    lab_proj = tmp_path / "2026" / "2026-12-08_DJI_Remote_Test"
    lab_proj.mkdir(parents=True)
    for th in ("thumbnail.jpg", "thumbnail_ua.jpg", "thumbnail_ru.jpg"):
        (lab_proj / th).write_bytes(b"\xff\xd8\xff\xd9")
    fake_mp4 = tmp_path / "lab.mp4"
    fake_mp4.write_bytes(b"\x00" * 128)
    sb_md = (
        "# Storyboard\n"
        "* **Primary:** `DJI GPS Remote Cockpit Test | Palm Springs`\n\n"
        "## 5. Production & YouTube Publishing Spec\n"
        "```yaml\n"
        "youtube_publishing:\n"
        "  release_tier: lab_exercise\n"
        "  default_privacy: public\n"
        "```\n"
    )
    (lab_proj / "Storyboard.md").write_text(sb_md, encoding="utf-8")
    tuning = StoryboardTuningSpec.from_storyboard_markdown(sb_md)
    assert tuning.release_tier == "lab_exercise"
    assert tuning.default_privacy == "unlisted"

    meta = generate_project_youtube_metadata(lab_proj, fake_mp4, thumb_mode="preserve")
    spec_obj = YoutubeMetadataSpec.model_validate(meta)
    assert spec_obj.release_tier == "lab_exercise"
    assert spec_obj.privacy_status == "unlisted"
    assert rp.LAB_EXERCISE_PLAYLIST_TITLE in spec_obj.playlists

    meta_p = lab_proj / "youtube_metadata.json"
    meta["strava_activity_id"] = 999888777
    meta_p.write_text(json.dumps(meta), encoding="utf-8")

    # Requesting --privacy public on lab_exercise via upload_cli_main raises ReleaseCadenceChallengeError
    with pytest.raises(rp.ReleaseCadenceChallengeError, match="Lab Leak"):
        upload_cli_main(["--metadata", str(meta_p), "--privacy", "public"])

    # output_facebook_promo_after_publish skips Strava overwriting for lab_exercise unless sync_strava=True
    strava_calls: list[dict] = []
    monkeypatch.setattr(
        si,
        "prepend_youtube_link_to_strava",
        lambda **kw: (
            strava_calls.append(kw)
            or {
                "status": "updated",
                "strava_url": "https://www.strava.com/activities/999888777",
                "activity_name": kw.get("new_title") or "Ride",
                "youtube_short_url": "https://youtu.be/BewW7isxklM",
                "prepend_line": "🎬 4K Video: https://youtu.be/BewW7isxklM",
                "preserved_existing_lines": 4,
            }
        ),
    )
    yp.output_facebook_promo_after_publish(meta_p, "https://www.youtube.com/watch?v=BewW7isxklM", sync_strava=False)
    assert strava_calls == []
    yp.output_facebook_promo_after_publish(meta_p, "https://www.youtube.com/watch?v=BewW7isxklM", sync_strava=True)
    assert len(strava_calls) == 1

    # 2. agvs-release-queue CLI (--queue-public "+48h", --queue-option-b-ru "+18h", status, run)
    feat_meta_p = tmp_path / "feat_youtube_metadata.json"
    feat_meta_p.write_text(
        json.dumps(
            {
                "project_name": "2026-12-12_Ceviche_Dinner",
                "release_tier": "main_feature",
                "published_video_id": "iwGDvMkWehg",
                "edition_urls": {"ru": "https://www.youtube.com/watch?v=6BPqslcLkPI"},
            }
        ),
        encoding="utf-8",
    )
    assert rp.main(["--queue-public", "+48h", "--metadata", str(feat_meta_p), "--queue-file", str(queue_p)]) == 0
    assert rp.main(["--queue-option-b-ru", "+66h", "--metadata", str(feat_meta_p), "--queue-file", str(queue_p)]) == 0
    assert rp.main(["status", "--queue-file", str(queue_p), "--ledger-file", str(ledger_p)]) == 0

    q_items = rp.load_release_queue(queue_p)
    assert len(q_items) == 2
    assert {q["video_id"] for q in q_items} == {"iwGDvMkWehg", "6BPqslcLkPI"}

    flipped_vids: list[str] = []
    future_t = rp.parse_utc_iso(q_items[0]["publish_after_utc"]) + dt.timedelta(minutes=5)
    run_res = rp.run_due_release_queue(
        now_utc=future_t,
        queue_path=queue_p,
        ledger_path=ledger_p,
        flip_fn=lambda vid: flipped_vids.append(vid),
    )
    assert flipped_vids == ["iwGDvMkWehg"]
    assert run_res["pending_not_due_count"] == 1
    assert any(r["video_id"] == "iwGDvMkWehg" for r in rp.load_public_release_ledger(ledger_p))


# ---------------------------------------------------------------------------
# 7. Telemetry HUD Low-Speed Hysteresis, 40m Grade Window & Skill/Config Drift
# ---------------------------------------------------------------------------
def test_telemetry_hud_low_speed_hysteresis_40m_grade_and_config_version() -> None:
    import inspect
    import re

    from agvs_core.config import get_studio_root, load_config
    from agvs_core.telemetry_gpx import (
        load_gpx_track,
        parse_gpx_with_summary,
        should_show_telemetry_hud,
    )

    assert inspect.signature(parse_gpx_with_summary).parameters["min_grade_window_m"].default == 40.0
    assert inspect.signature(load_gpx_track).parameters["min_grade_window_m"].default == 40.0

    # Walking the bike at a stop (2.1 mph, 0W) or coasting across a parking lot (3.1 mph, 0W, 0.4%) -> suppressed!
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=2.1, rolling_power_w=0.0, grade_pct=0.0) is False
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=3.1, rolling_power_w=20.0, grade_pct=0.8) is False

    # Grinding up a steep wall at 2.4 mph with >= 75W or >= 3.0% grade -> visible!
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=2.4, rolling_power_w=135.0, grade_pct=1.0) is True
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=2.3, rolling_power_w=0.0, grade_pct=5.2) is True
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=2.3, rolling_power_w=0.0, grade_pct=-3.5) is True

    # Normal riding >= 4.0 mph -> visible!
    assert should_show_telemetry_hud("VIDEO_001.MP4", rolling_speed_mph=4.0, rolling_power_w=0.0, grade_pct=0.0) is True

    #Hiking activity preserves its 0.8 mph threshold
    assert should_show_telemetry_hud("IMG_002.MOV", rolling_speed_mph=1.4, activity_type="hike_outdoor") is True

    # Verify studio.conf version >= 3.2.0 and storyboard/SKILL.md 5-section deduplication
    root = get_studio_root()
    conf_raw = json.loads((root / "studio.conf").read_text(encoding="utf-8"))
    assert tuple(int(x) for x in str(conf_raw["version"]).split(".")) >= (3, 2, 0)
    assert tuple(int(x) for x in str(load_config()["version"]).split(".")) >= (3, 2, 0)

    sb_skill = (root / ".agents" / "skills" / "storyboard" / "SKILL.md").read_text(encoding="utf-8")
    for sec_num in (1, 2, 3, 4, 5):
        matches = re.findall(rf"-\s*\*\*Section\s+{sec_num}:", sb_skill)
        assert len(matches) == 1, f"Expected exactly 1 Section {sec_num} bullet in storyboard/SKILL.md, got {len(matches)}"


# ---------------------------------------------------------------------------
# 8. Speech Card Pagination Anchored to `whisper-cli` Timestamps (`agvs_core/vintage_cards.py`)
# ---------------------------------------------------------------------------
def test_paginate_speech_segments_snaps_to_whisper_acoustic_onsets_with_zero_blank_gap() -> None:
    from agvs_core.vintage_cards import (
        _expand_auto_paginated_sub_items,
        paginate_speech_segments,
    )

    text = (
        "After forty-two years of continuous service at the village bakery, Encarnacio finally retired this autumn. "
        "Every cyclist climbing out of Pollensa still waves at her sunny terrace window."
    )

    # 1. Timeline-global whisper-cli timestamps with a 1.45s breathing pause (13.35s -> 14.80s)
    global_phrases = [
        {"text": "After forty-two years of continuous service at the village bakery,", "start_s": 10.15, "end_s": 11.90},
        {"text": "Encarnacio finally retired this autumn.", "start_s": 12.00, "end_s": 13.35},
        {"text": "Every cyclist climbing out of Pollensa still waves at her sunny terrace window.", "start_s": 14.80, "end_s": 17.90},
    ]
    snapped = paginate_speech_segments(
        text,
        start_s=10.0,
        total_dur_s=8.0,
        max_chars_per_page=115,
        timed_phrases=global_phrases,
    )
    assert len(snapped) == 2
    # Card 1 holds steady from 10.00s across the 13.35..14.80s breathing pause right up to 14.80s!
    assert snapped[0]["start_s"] == pytest.approx(10.00, abs=0.01)
    assert snapped[0]["dur_s"] == pytest.approx(4.80, abs=0.01)
    assert snapped[1]["start_s"] == pytest.approx(14.80, abs=0.01)
    assert snapped[1]["dur_s"] == pytest.approx(3.20, abs=0.01)
    # Zero blank visual gap & exact total duration conservation
    assert snapped[0]["start_s"] + snapped[0]["dur_s"] == pytest.approx(snapped[1]["start_s"], abs=1e-6)
    assert sum(p["dur_s"] for p in snapped) == pytest.approx(8.0, abs=0.01)

    # 2. Subclip-relative whisper-cli `offsets` (ms) on cross-language translation overlay
    ov = {
        "kind": "translation_subtitle",
        "file": "sub_cafe.png",
        "start_s": 25.0,
        "dur_s": 9.0,
        "spoken_lang": "ru",
        "english": text,
        "max_chars_per_page": 115,
        "timed_phrases": [
            {"offsets": {"from": 200, "to": 3600}, "text": "После сорока двух лет работы в пекарне Энкарнасьон вышла на пенсию."},
            {"offsets": {"from": 5400, "to": 8850}, "text": "Каждый велосипедист из Пойенсы всё так же машет её солнечному окну."},
        ],
    }
    expanded = _expand_auto_paginated_sub_items(ov)
    assert len(expanded) == 2
    assert expanded[0]["start_s"] == pytest.approx(25.0, abs=0.01)
    assert expanded[0]["dur_s"] == pytest.approx(5.40, abs=0.01)
    assert expanded[1]["start_s"] == pytest.approx(30.40, abs=0.01)
    assert expanded[1]["dur_s"] == pytest.approx(3.60, abs=0.01)

    # 3. Fallback when timed_phrases is None -> word-count proportional timing
    fallback = paginate_speech_segments(text, start_s=10.0, total_dur_s=8.0, max_chars_per_page=115, timed_phrases=None)
    assert len(fallback) == 2
    assert fallback[1]["start_s"] != pytest.approx(14.80, abs=0.05)
    assert sum(p["dur_s"] for p in fallback) == pytest.approx(8.0, abs=0.01)


# ---------------------------------------------------------------------------
# 9. Multi-Camera Rig, 4-Anchor Continuous-Roll Subclip Mining & Off-Bike Rules
# ---------------------------------------------------------------------------
def test_continuous_roll_subclip_mining_four_anchors_and_monotonic_reverse_angle() -> None:
    from agvs_core.config import get_studio_root
    from agvs_core.ingest_sync import (
        detect_multi_camera_overlaps,
        mine_continuous_roll_subclip_anchors,
    )

    rover_roll = {
        "filename": "VIDEO_20261213_093000.MP4",
        "media_type": "video",
        "source_device": "BleeqUP_Ranger_AI",
        "creation_time_utc": "2026-12-13T17:30:00Z",
        "duration_s": 420.0,  # 7-minute continuous roll
        "editorial": {
            "recommended_in_s": 0.5,
            "recommended_out_s": 4.5,
            "max_power_w": 385,
            "max_power_offset_s": 184.0,
            "max_speed_mph": 31.4,
            "max_speed_offset_s": 312.0,
        },
        "subclips": [
            {"segment": [92.0, 96.2], "description": "Lateral head-turn reveal across San Jacinto mountain ridge"},
            {"segment": [140.0, 141.8], "description": "Brief head turn (< 3.0s, must be ignored)"},
        ],
    }
    rear_dji_roll = {
        "filename": "DJI_20261213093100_0007_D.MP4",
        "media_type": "video",
        "source_device": "DJI_Osmo_Action_5_Pro",
        "creation_time_utc": "2026-12-13T17:31:00Z",  # starts +60.0s after Rover roll
        "duration_s": 360.0,
        "editorial": {"recommended_in_s": 0.0, "recommended_out_s": 4.0},
    }
    items = [rover_roll, rear_dji_roll]
    overlaps = detect_multi_camera_overlaps(items)
    assert len(overlaps) == 1
    assert overlaps[0]["offset_b_minus_a_s"] == pytest.approx(60.0)

    transcripts = {
        "VIDEO_20261213_093000.MP4": [
            {"start_s": 74.0, "end_s": 78.2, "text": "Voice bookmark: look at Nina drafting right behind me on CV Link!"}
        ]
    }
    mined = mine_continuous_roll_subclip_anchors(items, multi_camera_overlaps=overlaps, transcripts_by_file=transcripts)

    rover_kinds = {a["kind"] for a in mined["VIDEO_20261213_093000.MP4"]}
    assert {"whisper_speech_bookmark", "max_power_peak", "max_speed_peak", "rover_lateral_head_turn"}.issubset(rover_kinds)
    # Short 1.8s glance must NOT be mined as a >= 3.0s lateral head-turn
    ht_anchors = [a for a in mined["VIDEO_20261213_093000.MP4"] if a["kind"] == "rover_lateral_head_turn"]
    assert len(ht_anchors) == 1 and ht_anchors[0]["dur_s"] >= 3.0
    # Continuous roll editorial.recommended_in_s upgraded away from 0.5s clip start to high-signal mid-roll anchor
    assert rover_roll["editorial"]["recommended_in_s"] >= 70.0

    # Verify 180-degree reverse-angle handoff obeys src_in_B == src_out_A - offset_b_minus_a_s (zero time-rewind!)
    handoff = overlaps[0]["reverse_angle_handoff"]
    assert handoff["src_in_b"] == pytest.approx(handoff["src_out_a"] - handoff["offset_b_minus_a_s"], abs=0.01)
    assert handoff["time_rewind_s"] == 0.0
    assert any(a["kind"] == "reverse_angle_intercut" for a in mined["DJI_20261213093100_0007_D.MP4"])

    # Also verify full project_manifest.json dict input + `offline_dialogue_segments` key from real roadtrip/ingest runs
    manifest_dict = {
        "media_inventory": [
            {
                "filename": "DJI_20261213135641_0024_D.MP4",
                "media_type": "video",
                "source_device": "DJI_Osmo_Action_5_Pro",
                "duration_s": 195.06,
                "offline_dialogue_segments": [
                    {"start_s": 20.94, "end_s": 36.14, "text": "flexible on DJI mount I have my doubts about it"},
                ],
                "editorial": {"max_power_w": 354, "max_power_offset_s": 86.0},
            }
        ],
        "multi_camera_overlaps": [],
    }
    mined_manifest = mine_continuous_roll_subclip_anchors(manifest_dict)
    dji_kinds = {a["kind"] for a in mined_manifest["DJI_20261213135641_0024_D.MP4"]}
    assert {"whisper_speech_bookmark", "max_power_peak"} <= dji_kinds

    # Verify hardware, safety, OsmoAudio & CAMOLO MG-05 rules codified across docs
    root = get_studio_root()
    for rel_doc in ("editing_constitution.md", "GEMINI.md", ".agents/skills/storyboard/SKILL.md"):
        doc_txt = (root / rel_doc).read_text(encoding="utf-8")
        assert "128 GB" in doc_txt and "47 GB" in doc_txt, f"Missing matched 4h storage spec in {rel_doc}"
        assert "OsmoAudio" in doc_txt, f"Missing stopped cafe OsmoAudio exception in {rel_doc}"
        assert "CAMOLO MG-05" in doc_txt, f"Missing CAMOLO MG-05 MagSafe tripod rule in {rel_doc}"
        assert "inverted under-Garmin magnetic clip" in doc_txt, f"Missing strict safety rule in {rel_doc}"


def test_scrub_live_video_via_api_remediates_373_and_compacts_title(monkeypatch: pytest.MonkeyPatch) -> None:
    import agvs_core.youtube_pub as yp

    updates: list[dict] = []

    class FakeVideosResource:
        def list(self, **_kw):
            class _Req:
                def execute(self_inner):
                    return {
                        "items": [
                            {
                                "id": "SnamsoPyXKk",
                                "snippet": {
                                    "title": "First Ride with DJI Osmo Action 5 Pro & Mic Mini — Palm Springs Sunset Test (Wide vs Standard)",
                                    "description": "Rolling out from Casa de Oro №373 (#373) for Test #1 in Palm Springs!\n#PalmSprings #4K",
                                    "tags": ["Palm Springs", "Casa de Oro #373"],
                                    "categoryId": "17",
                                },
                                "localizations": {
                                    "ru": {
                                        "title": "Первый выезд с DJI Osmo Action 5 Pro и Mic Mini — закатный тест в Палм-Спрингс (Wide и Standard)",
                                        "description": "База Casa de Oro #373 в Палм-Спрингс, заезд #1.",
                                    }
                                },
                                "recordingDetails": {"recordingDate": "2026-12-02T00:00:00.000Z"},
                            }
                        ]
                    }
            return _Req()

        def update(self, **kw):
            updates.append(kw)
            class _Req:
                def execute(self_inner):
                    return kw["body"]
            return _Req()

    class FakeYT:
        def videos(self):
            return FakeVideosResource()

    monkeypatch.setattr(yp, "get_youtube_service", lambda: FakeYT())
    assert upload_cli_main(["--update-video-id", "SnamsoPyXKk", "--scrub-live", "--compact-titles"]) == 0
    assert len(updates) == 1
    sent = updates[0]["body"]
    assert "373" not in json.dumps(sent)
    assert "No. 1" in sent["snippet"]["description"]
    assert len(sent["snippet"]["title"]) <= 65
    assert len(sent["localizations"]["ru"]["title"]) <= 65

    # Verify space-separated leading-hyphen YouTube video IDs (e.g. `-5YtlUmyhbg`) parse cleanly across CLIs
    from agvs_core.release_pacing import main as rq_main, normalize_cli_leading_hyphen_video_ids

    assert normalize_cli_leading_hyphen_video_ids(["--update-video-id", "-5YtlUmyhbg"]) == ["--update-video-id=-5YtlUmyhbg"]
    assert normalize_cli_leading_hyphen_video_ids(["--set-privacy", "-5YtlUmyhbg", "public"]) == [
        "--set-privacy",
        "ytid:-5YtlUmyhbg",
        "public",
    ]
    assert upload_cli_main(["--update-video-id", "-5YtlUmyhbg", "--scrub-live", "--compact-titles"]) == 0
    assert updates[-1]["body"]["id"] == "-5YtlUmyhbg"









