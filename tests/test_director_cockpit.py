from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from agvs_core.director_cockpit import CockpitSpec, default_platform_columns, main as cockpit_main
from agvs_core.photo_restore import generate_vintage_story_illustration


def test_two_stage_cockpit_renders_visual_treatment_examples_and_platform_columns(tmp_path: Path) -> None:
    raw_dir = tmp_path / "2026-12-21_Test_Ride"
    raw_dir.mkdir(parents=True)

    still_bw = raw_dir / "scan_bw.jpg"
    still_col = raw_dir / "scan_color.jpg"
    thumb_en = raw_dir / "thumbnail.jpg"
    Image.new("RGB", (640, 360), (90, 90, 90)).save(still_bw, quality=85)
    Image.new("RGB", (640, 360), (45, 110, 180)).save(still_col, quality=85)
    Image.new("RGB", (640, 360), (180, 60, 45)).save(thumb_en, quality=85)

    vid_path = raw_dir / "clip_01.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:duration=2.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(vid_path),
        ],
        check=True,
    )

    song_path = raw_dir / "song_01.mp3"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=523:duration=5.0",
            "-c:a", "libmp3lame", "-b:a", "96k",
            str(song_path),
        ],
        check=True,
    )

    spec_data = {
        "stage": "creative",
        "project_name": "2026-12-21_Test_Ride",
        "title": "Test Ride — 2-Part Cockpit",
        "controlling_idea": "Testing visual AI examples and orthogonal platform matrix",
        "raw_dir": str(raw_dir),
        "music_candidates": [
            {
                "id": "m1",
                "file": str(song_path),
                "title": "Test Groove",
                "artist": "Epidemic Sound",
                "hook_start_s": 0.5,
                "hook_dur_s": 3.5,
                "selected": True,
            }
        ],
        "treatment_groups": [
            {
                "group_id": "archival_1981",
                "scene_ref": "TL-06",
                "title": "1981 Archival Photo Treatment",
                "selected_option_id": "opt_color",
                "options": [
                    {"id": "opt_bw", "label": "Original B&W", "desc": "Authentic darkroom grain", "file": "scan_bw.jpg", "kind": "image"},
                    {"id": "opt_color", "label": "Restored Color", "desc": "Full colorized print", "file": "scan_color.jpg", "kind": "image"},
                    {"id": "opt_skip", "label": "Skip Overlay", "desc": "Keep road video", "kind": "none"},
                ],
            }
        ],
        "stills": [
            {"id": "st1", "file": "scan_color.jpg", "title": "Summit Still", "kind": "image", "selected": True}
        ],
        "scenes": [
            {
                "id": "TL-01",
                "title": "Opening rollout",
                "refs": "#01–#03 · clip_01.mp4",
                "preview_src": "clip_01.mp4",
                "preview_start_s": 0.0,
                "preview_dur_s": 2.0,
                "short": {"s": 12, "desc": "12s tight hook"},
                "medium": {"s": 24, "desc": "24s balanced opening"},
                "full": {"s": 36, "desc": "36s full rollout"},
                "default_tier": "medium",
            }
        ],
        "packaging": {
            "youtube_title_en": "70s Smokie, AI Coach Roasts & CV Link Mysteries",
            "youtube_title_ru": "Smokie 70-х и загадки велотрассы CV Link",
            "timeline_duration_s": 854.2,
            "qa_summary": "QA Passed (P0=0, P1=0)",
            "thumbnails": [
                {"id": "th_en", "label": "YouTube EN (4K)", "file": "thumbnail.jpg", "qa_passed": True}
            ],
        },
        "platforms": [p.model_dump() for p in default_platform_columns("2026-12-23 19:45 PST")],
    }

    spec_path = tmp_path / "cockpit_spec.json"
    spec_path.write_text(json.dumps(spec_data), encoding="utf-8")

    # Part 1: Creative
    html_p1 = tmp_path / "part1.html"
    assert cockpit_main(["--spec", str(spec_path), "--stage", "creative", "--html-out", str(html_p1)]) == 0
    txt_p1 = html_p1.read_text(encoding="utf-8")
    assert '"opt_bw":"' in txt_p1
    assert '"opt_color":"' in txt_p1
    assert '"m1":"' in txt_p1
    assert '"TL-01":"' in txt_p1
    _assert_inline_js_valid(txt_p1, tmp_path / "check_p1.js")

    # Part 2: Publish Matrix
    html_p2 = tmp_path / "part2.html"
    assert cockpit_main(["--spec", str(spec_path), "--stage", "publish", "--html-out", str(html_p2)]) == 0
    txt_p2 = html_p2.read_text(encoding="utf-8")
    assert '"youtube_en"' in txt_p2
    assert '"youtube_ru"' in txt_p2
    assert '"flickr"' in txt_p2
    assert '"th_en":"' in txt_p2
    assert '"subtitle_languages":["en","ua","ru"]' in txt_p2
    _assert_inline_js_valid(txt_p2, tmp_path / "check_p2.js")


def test_cockpit_supports_default_en_ua_ru_subtitles_and_oneoff_es_vo_or_turkish_subtitles(tmp_path: Path) -> None:
    raw_dir = tmp_path / "2026-05-01_Mallorca_Spanish_Ride"
    raw_dir.mkdir(parents=True)
    thumb = raw_dir / "thumbnail.jpg"
    Image.new("RGB", (640, 360), (200, 120, 40)).save(thumb, quality=85)

    # Default CockpitSpec automatically populates EN/UA/RU subtitle defaults
    default_spec = CockpitSpec(project_name="2026-12-21_Defaults", title="Default Subtitles Test")
    assert default_spec.settings.subtitle_languages == ["en", "ua", "ru"]

    # One-off movie with Spanish (ES) primary VO + Turkish (TR) subtitle track + YouTube ES platform column
    cols = [p.model_dump() for p in default_platform_columns()]
    cols.append(
        {
            "platform_id": "youtube_es",
            "label": "YouTube (ES)",
            "icon_badge": "YT · ES",
            "enabled": True,
            "audio_track": "es",
            "resolution": "4k_uhd",
            "visibility": "unlisted",
            "supports_flip_queue": True,
            "flip_policy": "enqueue_84h_fifo",
            "priority": "normal",
        }
    )
    spec_data = {
        "stage": "combined",
        "project_name": "2026-05-01_Mallorca_Spanish_Ride",
        "title": "Mallorca Coastal Climb",
        "raw_dir": str(raw_dir),
        "settings": {
            "primary_language": "es",
            "subtitle_languages": ["en", "ua", "ru", "es", "tr"],
            "hud_mode": "auto",
            "execution_flow": "autopilot_end_to_end",
        },
        "packaging": {
            "youtube_title_en": "Mallorca Coastal Climb | Sa Calobra",
            "youtube_title_ru": "Мальорка: подъём Са-Калобра",
            "localized_titles": {
                "es": "Ascenso a Sa Calobra en Mallorca",
                "tr": "Mallorca Sa Calobra Tırmanışı",
            },
            "timeline_duration_s": 610.0,
            "thumbnails": [
                {"id": "th_es", "label": "YouTube ES (4K)", "file": "thumbnail.jpg", "qa_passed": True}
            ],
        },
        "platforms": cols,
    }
    spec_path = tmp_path / "oneoff_spec.json"
    spec_path.write_text(json.dumps(spec_data), encoding="utf-8")

    html_out = tmp_path / "oneoff_combined.html"
    assert cockpit_main(["--spec", str(spec_path), "--stage", "combined", "--html-out", str(html_out)]) == 0
    txt = html_out.read_text(encoding="utf-8")
    assert '"primary_language":"es"' in txt
    assert '"subtitle_languages":["en","ua","ru","es","tr"]' in txt
    assert '"youtube_es"' in txt
    assert '"Ascenso a Sa Calobra en Mallorca"' in txt
    _assert_inline_js_valid(txt, tmp_path / "check_oneoff.js")


def _assert_inline_js_valid(html_text: str, js_out: Path) -> None:
    import re
    import shutil

    blocks = re.findall(r"<script>(.*?)</script>", html_text, flags=re.DOTALL)
    assert len(blocks) == 1, "Expected exactly 1 inline <script> block"
    js_out.write_text(blocks[0], encoding="utf-8")
    node_bin = shutil.which("node")
    if node_bin:
        subprocess.run([node_bin, "--check", str(js_out)], check=True)


def test_conceptual_illustration_enforces_no_invented_stranger_face_or_uses_subject_ref(tmp_path: Path) -> None:
    dummy_im = Image.new("RGB", (1600, 900), (242, 236, 225))
    out1 = tmp_path / "illust_no_ref.jpg"
    captured_calls: list[dict] = []

    def _fake_gen(**kwargs):
        captured_calls.append(kwargs)
        return dummy_im.copy(), True

    with patch("agvs_core.photo_restore._generate_or_load_cached_image", side_effect=_fake_gen):
        generate_vintage_story_illustration(
            prompt="Frozen 8-scoop Hammer fuel bottle vs Fig Bar wrapper",
            output_path=out1,
        )
        assert out1.exists()
        assert captured_calls[-1]["source_image_path"] is None
        assert "NO INVENTED FACES RULE" in captured_calls[-1]["prompt"]

        ref_photo = tmp_path / "real_rider.jpg"
        Image.new("RGB", (800, 600), (200, 180, 160)).save(ref_photo)
        out2 = tmp_path / "illust_with_ref.jpg"
        generate_vintage_story_illustration(
            prompt="2015 climb vs 2026 Palm Springs Fig Bar cruise",
            output_path=out2,
            subject_reference_path=ref_photo,
        )
        assert out2.exists()
        assert captured_calls[-1]["source_image_path"] == ref_photo.resolve()
        assert "LIKENESS LOCK" in captured_calls[-1]["prompt"]


def test_cockpit_part2_only_shows_strava_section_when_actual_strava_activity_exists(tmp_path: Path) -> None:
    import shutil

    node_bin = shutil.which("node")

    # 1. Non-activity Vlog (e.g. Circus / Party / Dinner): zero .gpx/.fit and zero Strava ID in folder
    vlog_dir = tmp_path / "2026-12-19_Circus_Vlog"
    vlog_raw = tmp_path / "raw_circus"
    vlog_dir.mkdir(parents=True)
    vlog_raw.mkdir(parents=True)
    (vlog_dir / "Storyboard.md").write_text("# Storyboard: Circus Show Night\nNo cycling or GPS track.\n", encoding="utf-8")

    vlog_spec_path = vlog_dir / "cockpit_spec.json"
    vlog_spec_path.write_text(
        json.dumps(
            {
                "stage": "publish",
                "project_name": "2026-12-19_Circus",
                "title": "Caballero Circus Night in Coachella Valley",
                "raw_dir": str(vlog_raw),
                "packaging": {
                    "youtube_title_en": "Caballero Circus Night in Coachella Valley",
                    "youtube_title_ru": "Цирк братьев Кабальеро в Палм-Спрингс",
                    # Even if an agent mistakenly passed strava_title_options on a vlog, auto-detect suppresses Strava!
                    "strava_title_options": ["Accidental Fake Strava Option"],
                    "timeline_duration_s": 210.0,
                },
            }
        ),
        encoding="utf-8",
    )
    vlog_html = tmp_path / "circus_part2.html"
    assert cockpit_main(["--spec", str(vlog_spec_path), "--stage", "publish", "--html-out", str(vlog_html)]) == 0
    vlog_txt = vlog_html.read_text(encoding="utf-8")
    assert '"has_strava_activity":false' in vlog_txt
    _assert_inline_js_valid(vlog_txt, tmp_path / "check_vlog.js")

    # 2. Ride project with an actual GPX / Strava activity in raw_dir -> has_strava_activity: true
    ride_dir = tmp_path / "2026-12-22_Ride_Project"
    ride_raw = tmp_path / "raw_ride"
    ride_dir.mkdir(parents=True)
    ride_raw.mkdir(parents=True)
    (ride_raw / "ride.gpx").write_text("<gpx></gpx>", encoding="utf-8")
    ride_spec_path = ride_dir / "cockpit_spec.json"
    ride_spec_path.write_text(
        json.dumps(
            {
                "stage": "publish",
                "project_name": "2026-12-22_Ride",
                "title": "Morning Desert Loop",
                "raw_dir": str(ride_raw),
                "packaging": {
                    "youtube_title_en": "Morning Desert Loop",
                    "strava_title_options": ["Wry Ride Title #1"],
                    "timeline_duration_s": 300.0,
                },
            }
        ),
        encoding="utf-8",
    )
    ride_html = tmp_path / "ride_part2.html"
    assert cockpit_main(["--spec", str(ride_spec_path), "--stage", "publish", "--html-out", str(ride_html)]) == 0
    ride_txt = ride_html.read_text(encoding="utf-8")
    assert '"has_strava_activity":true' in ride_txt
    if node_bin:
        _assert_inline_js_valid(ride_txt, tmp_path / "check_ride.js")


def test_parenthetical_safe_strava_and_chat_title_derivation() -> None:
    from agvs_core.strava_intel import clean_strava_title_from_video_title
    from agvs_core.title_sync import compact_sidebar_chat_title

    assert (
        clean_strava_title_from_video_title("Beat the 2:30 Circus Deadline (Without Going Full Gas)")
        == "Beat the 2:30 Circus Deadline (Without Full Gas)"
    )
    assert (
        clean_strava_title_from_video_title(
            "Beat the 2:30 Circus Deadline (Without Assembling Another Kalashnikov Race)"
        )
        == "Beat the 2:30 Circus Deadline"
    )
    assert (
        clean_strava_title_from_video_title("$20 Tickets & A 65-Year Mexican Circus in Palm Springs")
        == "$20 Tickets & A 65-Year Mexican Circus"
    )
    assert (
        compact_sidebar_chat_title("2026-12-19", "Short Hook (With Extra Words Inside That Push Over Limit)")
        == "2026-12-19 Short Hook"
    )


def test_controlling_idea_cascade_syncs_linked_treatments_and_drop_scenes(tmp_path: Path) -> None:
    import re
    import shutil

    spec_data = {
        "stage": "creative",
        "project_name": "2026-12-28_Cascade_Test",
        "title": "Cascade Test Ride",
        "selected_controlling_idea_id": "idea_full_prologue",
        "controlling_idea_options": [
            {
                "id": "idea_full_prologue",
                "label": "Include Prologue",
                "idea": "Full 3-act story with morning prologue.",
                "linked_treatments": {"tg_prologue": "opt_with_prologue"},
                "drop_scenes": [],
            },
            {
                "id": "idea_road_only",
                "label": "Road Rollout Only",
                "idea": "Start directly on the road at rollout.",
                "linked_treatments": {"tg_prologue": "opt_road_only"},
                "drop_scenes": ["TL-01"],
            },
            {
                "id": "idea_short_tier",
                "label": "Short Cut",
                "idea": "Tight punchy version across all scenes.",
                "linked_treatments": {"tg_prologue": "opt_with_prologue"},
                "drop_scenes": [],
                "scene_tier": "short",
            },
        ],
        "treatment_groups": [
            {
                "group_id": "tg_prologue",
                "scene_ref": "TL-01",
                "title": "Opening Act Choice",
                "selected_option_id": "opt_with_prologue",
                "options": [
                    {"id": "opt_with_prologue", "label": "36s Prologue", "kind": "none"},
                    {"id": "opt_road_only", "label": "Skip Home Clips", "kind": "none"},
                ],
            },
            {
                "group_id": "tg_unrelated",
                "scene_ref": "TL-02",
                "title": "Unrelated Visual Choice",
                "selected_option_id": "opt_u1",
                "options": [
                    {"id": "opt_u1", "label": "Option U1", "kind": "none"},
                    {"id": "opt_u2", "label": "Option U2", "kind": "none"},
                ],
            },
        ],
        "scenes": [
            {
                "id": "TL-01",
                "title": "Pre-Ride Prologue",
                "short": {"s": 24, "desc": "24s"},
                "medium": {"s": 36, "desc": "36s"},
                "full": {"s": 48, "desc": "48s"},
                "default_tier": "medium",
            },
            {
                "id": "TL-02",
                "title": "Road Rollout",
                "short": {"s": 20, "desc": "20s"},
                "medium": {"s": 28, "desc": "28s"},
                "full": {"s": 38, "desc": "38s"},
                "default_tier": "medium",
            },
        ],
    }

    parsed = CockpitSpec.model_validate(spec_data)
    assert parsed.controlling_idea_options[1].drop_scenes == ["TL-01"]
    assert parsed.controlling_idea_options[1].linked_treatments == {"tg_prologue": "opt_road_only"}
    assert parsed.controlling_idea_options[2].scene_tier == "short"

    spec_path = tmp_path / "cascade_spec.json"
    spec_path.write_text(json.dumps(spec_data), encoding="utf-8")
    html_out = tmp_path / "cascade_part1.html"
    assert cockpit_main(["--spec", str(spec_path), "--stage", "creative", "--html-out", str(html_out)]) == 0
    html_txt = html_out.read_text(encoding="utf-8")
    _assert_inline_js_valid(html_txt, tmp_path / "check_cascade.js")

    node_bin = shutil.which("node")
    if node_bin:
        script_body = re.findall(r"<script>(.*?)</script>", html_txt, flags=re.DOTALL)[0]
        harness = f"""
const els = {{}};
function makeEl(id) {{
  return {{
    id,
    value: "",
    textContent: "",
    innerHTML: "",
    className: "",
    style: {{}},
    dataset: {{}},
    children: [],
    checked: false,
    classList: {{ add(){{}}, remove(){{}}, toggle(){{}}, contains(){{ return false; }} }},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelector() {{ return makeEl("q"); }},
    addEventListener() {{}},
    setAttribute() {{}},
    focus() {{}},
    select() {{}},
    setSelectionRange() {{}},
    scrollIntoView() {{}},
  }};
}}
global.document = {{
  getElementById(id) {{ if (!els[id]) els[id] = makeEl(id); return els[id]; }},
  createElement(tag) {{ return makeEl(tag); }},
  addEventListener() {{}},
  body: makeEl("body"),
}};
global.window = {{ addEventListener() {{}}, getSelection() {{ return {{ removeAllRanges(){{}}, addRange(){{}} }}; }} }};
global.navigator = {{}};
{script_body}

const assert = require("assert");
// Initial state: idea_full_prologue -> 36 + 28 = 64s, both scenes kept
assert.strictEqual(activeMovieDurationSec(), 64);
assert.strictEqual(TREATMENT_GROUPS[0].selected_option_id, "opt_with_prologue");

// User tweaks unrelated group tg_unrelated -> opt_u2
pickTreatmentOption(1, "opt_u2");
assert.strictEqual(TREATMENT_GROUPS[1].selected_option_id, "opt_u2");

// Select idea_road_only -> drops TL-01 (28s left), switches tg_prologue -> opt_road_only, keeps tg_unrelated = opt_u2
pickControllingIdea("idea_road_only");
assert.strictEqual(activeMovieDurationSec(), 28);
assert.strictEqual(sceneState[0].enabled, false);
assert.strictEqual(sceneState[1].enabled, true);
assert.strictEqual(TREATMENT_GROUPS[0].selected_option_id, "opt_road_only");
assert.strictEqual(TREATMENT_GROUPS[1].selected_option_id, "opt_u2");
assert(document.getElementById("recipePreview").textContent.includes('tg_prologue: "opt_road_only"'));
assert(document.getElementById("recipePreview").textContent.includes("dropped_scenes (1): TL-01"));

// Manual override still works after cascade (re-check TL-01 manually)
toggleRow(0);
assert.strictEqual(sceneState[0].enabled, true);
assert.strictEqual(activeMovieDurationSec(), 64);

// Select idea_road_only again -> unchecks TL-01 again, then switch back to idea_full_prologue -> re-checks TL-01 & restores opt_with_prologue
selectIdea("idea_road_only");
assert.strictEqual(sceneState[0].enabled, false);
pickControllingIdea("idea_full_prologue");
assert.strictEqual(sceneState[0].enabled, true);
assert.strictEqual(sceneState[1].enabled, true);
assert.strictEqual(activeMovieDurationSec(), 64);
assert.strictEqual(TREATMENT_GROUPS[0].selected_option_id, "opt_with_prologue");
assert.strictEqual(TREATMENT_GROUPS[1].selected_option_id, "opt_u2");

// Select idea_short_tier -> switches both scenes to short (24 + 20 = 44s)
pickControllingIdea("idea_short_tier");
assert.strictEqual(activeMovieDurationSec(), 44);
assert.strictEqual(sceneState[0].tier, "short");
assert.strictEqual(sceneState[1].tier, "short");
"""
        harness_path = tmp_path / "run_cascade_harness.js"
        harness_path.write_text(harness, encoding="utf-8")
        subprocess.run([node_bin, str(harness_path)], check=True)


def test_dynamic_flickr_4k_vs_1080p_resolution_and_live_tier_cap_sync(tmp_path: Path) -> None:
    import re
    import shutil

    from agvs_core.director_cockpit import can_fit_clean_4k_within_cap, projected_native_4k_mb

    # 1. Python helper & default_platform_columns across all 3 Flickr 4K regimes
    assert projected_native_4k_mb(120.0) == 690
    assert projected_native_4k_mb(289.9) == 1667
    assert projected_native_4k_mb(492.0) == 2829
    assert projected_native_4k_mb(184.15, actual_4k_size_mb=955.0) == 955

    # Regime A (120s native 4K <= 980 MB) -> 4k_uhd
    assert can_fit_clean_4k_within_cap(120.0) is True
    cols_short = {c.platform_id: c for c in default_platform_columns(duration_s=120.0)}
    assert cols_short["flickr"].max_size_mb == 980
    assert cols_short["flickr"].resolution == "4k_uhd"

    # Regime B (290s / 4m50s rate-capped 4K @ ~27 Mbps >= 20 Mbps, up to 390s) -> 4k_uhd!
    assert can_fit_clean_4k_within_cap(290.0) is True
    assert can_fit_clean_4k_within_cap(390.0) is True
    cols_mid = {c.platform_id: c for c in default_platform_columns(duration_s=290.0)}
    assert cols_mid["flickr"].resolution == "4k_uhd"

    # Regime C (492s / 8m12s -> <20 Mbps under <1 GB) -> 1080p_hd!
    assert can_fit_clean_4k_within_cap(395.0) is False
    assert can_fit_clean_4k_within_cap(492.0) is False
    cols_long = {c.platform_id: c for c in default_platform_columns(duration_s=492.0)}
    assert cols_long["flickr"].resolution == "1080p_hd"

    node_bin = shutil.which("node")

    def _run_cockpit_node_script(html_txt: str, assertions_js: str, name: str) -> None:
        _assert_inline_js_valid(html_txt, tmp_path / f"syntax_{name}.js")
        if not node_bin:
            return
        script_body = re.findall(r"<script>(.*?)</script>", html_txt, flags=re.DOTALL)[0]
        harness = f"""
const els = {{}};
function makeEl(id) {{
  return {{
    id,
    value: "",
    textContent: "",
    innerHTML: "",
    className: "",
    style: {{}},
    dataset: {{}},
    children: [],
    checked: false,
    classList: {{ add(){{}}, remove(){{}}, toggle(){{}}, contains(){{ return false; }} }},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelector() {{ return makeEl("q"); }},
    addEventListener() {{}},
    setAttribute() {{}},
    focus() {{}},
    select() {{}},
    setSelectionRange() {{}},
    scrollIntoView() {{}},
  }};
}}
global.document = {{
  getElementById(id) {{ if (!els[id]) els[id] = makeEl(id); return els[id]; }},
  createElement(tag) {{ return makeEl(tag); }},
  addEventListener() {{}},
  body: makeEl("body"),
}};
global.window = {{ addEventListener() {{}}, getSelection() {{ return {{ removeAllRanges(){{}}, addRange(){{}} }}; }} }};
global.navigator = {{}};
{script_body}
const assert = require("assert");
{assertions_js}
"""
        hp = tmp_path / f"run_{name}.js"
        hp.write_text(harness, encoding="utf-8")
        subprocess.run([node_bin, str(hp)], check=True)

    # 2. Regime A — Native 4K Fits (120s, ~690 MB <= 980 MB): auto-selects 4k_uhd with native badge
    short_spec_path = tmp_path / "short_120s.json"
    short_spec_path.write_text(
        json.dumps(
            {
                "stage": "publish",
                "project_name": "2026-12-28_Short_120s",
                "title": "Short 2-Min Desert Spin",
                "packaging": {"youtube_title_en": "Short 2-Min Desert Spin", "timeline_duration_s": 120.0},
            }
        ),
        encoding="utf-8",
    )
    short_html = tmp_path / "short_part2.html"
    assert cockpit_main(["--spec", str(short_spec_path), "--stage", "publish", "--html-out", str(short_html)]) == 0
    _run_cockpit_node_script(
        short_html.read_text(encoding="utf-8"),
        """
const flickr = PLATFORMS.find(p => p.platform_id === "flickr");
assert.strictEqual(flickr.resolution, "4k_uhd");
const bodyHtml = document.getElementById("platBody").innerHTML;
assert(bodyHtml.includes("4K UHD (~690 MB)"), "Expected 4K UHD (~690 MB) option label");
assert(bodyHtml.includes("✓ 4K UHD (~690 MB native) fits Flickr 1 GB limit — preferred 4K auto-selected"));
assert(document.getElementById("recipePreview").textContent.includes('flickr: { publish: true, audio: "ru", res: "4k_uhd"'));
""",
        "regime_a_120s",
    )

    # 3. Regime B — Rate-Capped 4K Fits at >=20 Mbps (290s / 4m50s, ~27 Mbps -> ~945 MB vs ~1,668 MB raw): auto-selects 4k_uhd!
    mid_spec_path = tmp_path / "mid_290s.json"
    mid_spec_path.write_text(
        json.dumps(
            {
                "stage": "publish",
                "project_name": "2026-12-28_Mid_290s",
                "title": "4m 50s Ride Routine",
                "packaging": {"youtube_title_en": "4m 50s Ride Routine", "timeline_duration_s": 290.0},
            }
        ),
        encoding="utf-8",
    )
    mid_html = tmp_path / "mid_part2.html"
    assert cockpit_main(["--spec", str(mid_spec_path), "--stage", "publish", "--html-out", str(mid_html)]) == 0
    _run_cockpit_node_script(
        mid_html.read_text(encoding="utf-8"),
        """
const flickr = PLATFORMS.find(p => p.platform_id === "flickr");
assert.strictEqual(flickr.resolution, "4k_uhd");
const bodyHtml = document.getElementById("platBody").innerHTML;
assert(bodyHtml.includes("Mbps — fits &lt;1 GB)"), "Expected rate-capped 4K dropdown label");
assert(bodyHtml.includes("✓ 4K UHD fits Flickr 1 GB limit via ~27 Mbps smart rate-cap"));
assert(bodyHtml.includes("vs ~1,668 MB raw) — preferred 4K auto-selected"));
assert(document.getElementById("recipePreview").textContent.includes('flickr: { publish: true, audio: "ru", res: "4k_uhd"'));
""",
        "regime_b_290s",
    )

    # 4. Regime C — Too Long for Clean 4K <1 GB (492s / 8m12s, <20 Mbps): auto-selects 1080p_hd!
    long_spec_path = tmp_path / "long_492s.json"
    long_spec_path.write_text(
        json.dumps(
            {
                "stage": "publish",
                "project_name": "2026-12-28_Long_492s",
                "title": "8m 12s Tramway Climb & Descent",
                "packaging": {"youtube_title_en": "8m 12s Tramway Climb & Descent", "timeline_duration_s": 492.0},
            }
        ),
        encoding="utf-8",
    )
    long_html = tmp_path / "long_part2.html"
    assert cockpit_main(["--spec", str(long_spec_path), "--stage", "publish", "--html-out", str(long_html)]) == 0
    _run_cockpit_node_script(
        long_html.read_text(encoding="utf-8"),
        """
const flickr = PLATFORMS.find(p => p.platform_id === "flickr");
assert.strictEqual(flickr.resolution, "1080p_hd");
const bodyHtml = document.getElementById("platBody").innerHTML;
assert(bodyHtml.includes("4K UHD (~2,829 MB — &gt;1 GB cap, &lt;20 Mbps)"));
assert(bodyHtml.includes("1080p HD (~713 MB — fits &lt;1 GB)"));
assert(bodyHtml.includes("ℹ️ Movie length exceeds clean 4K &lt;1 GB budget (&lt;20 Mbps) — 1080p HD (~713 MB) auto-selected"));
assert(document.getElementById("recipePreview").textContent.includes('flickr: { publish: true, audio: "ru", res: "1080p_hd"'));
""",
        "regime_c_492s",
    )

    # 5. Live JS tier/scene runtime transitions across all 3 regimes (Full 492s <-> Medium 290s <-> Short 120s) + manual pin
    live_spec_path = tmp_path / "live_combined.json"
    live_spec_path.write_text(
        json.dumps(
            {
                "stage": "combined",
                "project_name": "2026-12-28_Live_Tier_Switch",
                "title": "Dynamic 3-Regime Flickr Resolution Switch",
                "scenes": [
                    {
                        "id": "TL-01",
                        "title": "Scene 1",
                        "short": {"s": 60, "desc": "60s"},
                        "medium": {"s": 145, "desc": "145s"},
                        "full": {"s": 246, "desc": "246s"},
                        "default_tier": "full",
                    },
                    {
                        "id": "TL-02",
                        "title": "Scene 2",
                        "short": {"s": 60, "desc": "60s"},
                        "medium": {"s": 145, "desc": "145s"},
                        "full": {"s": 246, "desc": "246s"},
                        "default_tier": "full",
                    },
                ],
                "packaging": {"youtube_title_en": "Dynamic 3-Regime Flickr Resolution Switch"},
            }
        ),
        encoding="utf-8",
    )
    live_html = tmp_path / "live_combined.html"
    assert cockpit_main(["--spec", str(live_spec_path), "--stage", "combined", "--html-out", str(live_html)]) == 0
    _run_cockpit_node_script(
        live_html.read_text(encoding="utf-8"),
        """
const flickrIdx = PLATFORMS.findIndex(p => p.platform_id === "flickr");
const flickr = PLATFORMS[flickrIdx];

// Starts at Full (492s -> Regime C <20 Mbps) -> auto-selects 1080p_hd
assert.strictEqual(activeMovieDurationSec(), 492);
assert.strictEqual(flickr.resolution, "1080p_hd");

// Switch to Medium (290s / 4m50s -> Regime B ~27 Mbps rate-capped 4K) -> auto-snaps to 4k_uhd!
applyPreset("medium");
assert.strictEqual(activeMovieDurationSec(), 290);
assert.strictEqual(flickr.resolution, "4k_uhd");
assert(document.getElementById("platBody").innerHTML.includes("smart rate-cap"));
assert(document.getElementById("recipePreview").textContent.includes('flickr: { publish: true, audio: "ru", res: "4k_uhd"'));

// Switch to Short (120s -> Regime A native 4K ~690 MB) -> stays 4k_uhd with native badge!
applyPreset("short");
assert.strictEqual(activeMovieDurationSec(), 120);
assert.strictEqual(flickr.resolution, "4k_uhd");
assert(document.getElementById("platBody").innerHTML.includes("✓ 4K UHD (~690 MB native) fits Flickr 1 GB limit"));

// Switch back to Full (492s -> Regime C) -> auto-snaps back to 1080p_hd!
applyPreset("full");
assert.strictEqual(activeMovieDurationSec(), 492);
assert.strictEqual(flickr.resolution, "1080p_hd");

// Unchecking TL-02 drops runtime 492s -> 246s (Regime B rate-capped 4K!) -> auto-snaps to 4k_uhd!
toggleRow(1);
assert.strictEqual(activeMovieDurationSec(), 246);
assert.strictEqual(flickr.resolution, "4k_uhd");

// Re-enable TL-02 (back to 492s -> 1080p_hd), then manually pin 4k_uhd
toggleRow(1);
assert.strictEqual(flickr.resolution, "1080p_hd");
updatePlatformField(flickrIdx, "resolution", "4k_uhd");
assert.strictEqual(flickr.resolution, "4k_uhd");
assert(document.getElementById("platBody").innerHTML.includes("⚠️ Movie length exceeds clean 4K &lt;1 GB budget (&lt;20 Mbps; ~2,829 MB raw)"));

// Manual pin persists across subsequent tier switches
applyPreset("short");
applyPreset("full");
assert.strictEqual(flickr.resolution, "4k_uhd");
""",
        "live_3_regime_switch",
    )




