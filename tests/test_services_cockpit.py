"""
Phase 2/3 Golden Regression Tests — `agvs_core.services`, Thin CLI Shims & Human Approval Gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agvs_core.config import get_studio_root, resolve_bgm_track_path
from agvs_core.music_catalog import search_personal_music_library
from agvs_core.rover_music_sync import (
    compute_scene_interject_bgm_plan,
    compute_timeline_bgm_sync_plan,
)
from agvs_core.schemas import TimelineSpec
from agvs_core.youtube_pub import format_music_credit
from agvs_core.services import (
    HumanApprovalRequiredError,
    ProgressEvent,
    inspect_project,
    list_projects,
    preview_bgm_command,
    publish_flickr,
    publish_youtube,
    validate_spec,
)

GOLDEN_PROJECTS = [
    "2026-11-05_Femenia_Climbing",
    "2026-11-10_Another_Day_In_Paradise",
]


def test_project_service_discovers_and_validates_golden_projects() -> None:
    projects = list_projects(year="2026")
    ids = {p["project_id"] for p in projects}
    for proj_id in GOLDEN_PROJECTS:
        assert proj_id in ids
        summary = inspect_project(proj_id)
        assert summary["project_id"] == proj_id
        assert summary["catalog_relpath"] == f"04_Project_Catalog/2026/{proj_id}"
        assert summary["manifest"] is not None
        assert summary["timeline_spec"] is not None
        manifest, spec = validate_spec(proj_id)
        assert manifest is not None
        assert len(spec.cuts) in (27, 61)


def test_publish_service_enforces_mandatory_human_approval_gate() -> None:
    for bad_token in (None, "", "   "):
        with pytest.raises(HumanApprovalRequiredError):
            publish_youtube("2026-11-05_Femenia_Climbing", human_approved_token=bad_token)
        with pytest.raises(HumanApprovalRequiredError):
            publish_flickr("2026-11-05_Femenia_Climbing", human_approved_token=bad_token)


def test_preview_bgm_command_and_progress_event_contract() -> None:
    cmd = preview_bgm_command("04_Warm_Social_And_Retro/085bpm_WarmChillhop_Snails_Creatormix.mp3", seconds=10)
    assert cmd[1:3] == ["-t", "10"]
    assert cmd[3].endswith("03_Audio_Library/01_Curated_BGM/04_Warm_Social_And_Retro/085bpm_WarmChillhop_Snails_Creatormix.mp3")

    ev = ProgressEvent(stage="build", step="validate", pct=10.0, message="Validating spec")
    assert ev.stage == "build"
    assert ev.pct == 10.0


def test_personal_imusic_portable_path_resolution_and_credit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_music = tmp_path / "iMusic"
    track_file = fake_music / "Chris Norman" / "Interchange" / "07 Mistral Moonlight.mp3"
    track_file.parent.mkdir(parents=True, exist_ok=True)
    track_file.write_bytes(b"ID3")
    monkeypatch.setenv("PERSONAL_MUSIC_DIR", str(fake_music))

    portable_ref = "personal_music/Chris Norman/Interchange/07 Mistral Moonlight.mp3"
    resolved = resolve_bgm_track_path(portable_ref)
    assert resolved == track_file.resolve()

    cmd = preview_bgm_command(portable_ref, seconds=10)
    assert cmd[1:3] == ["-t", "10"]
    assert cmd[3] == str(track_file.resolve())

    results = search_personal_music_library(query="mistral", exclude_used=False)
    assert len(results) == 1
    assert results[0]["path"] == portable_ref
    assert results[0]["artist"] == "Chris Norman"
    assert results[0]["track_title"] == "Mistral Moonlight"

    credit = format_music_credit(portable_ref)
    assert credit == '"Mistral Moonlight" by Chris Norman (Interchange)'


def test_rover_diegetic_music_sync_plan_and_bgm_in_s_schema() -> None:
    rel_track = "personal_music/Lynyrd Skynyrd/The Essential Lynyrd Skynyrd (Disc 1)/06 Simple Man.mp3"
    plan = compute_timeline_bgm_sync_plan(
        bgm_relpath=rel_track,
        timeline_cut_start_s=118.600,
        cut_src_in_s=7.200,
        song_offset_at_clip_zero_s=291.505,
        song_duration_s=358.725,
        timeline_total_dur_s=145.300,
    )
    assert plan["mode"] == "single_continuous_lock"
    assert plan["song_pos_at_cut_s"] == pytest.approx(298.705)
    assert plan["bgm_in_s"] == pytest.approx(180.105)
    assert plan["wraps_end_of_song"] is False

    spec = TimelineSpec.model_validate(
        {
            "project_name": "2026-12-08_Sync_Test",
            "bgm_track": rel_track,
            "bgm_in_s": plan["bgm_in_s"],
            "cuts": [{"cut_num": 1, "source": "clip.mp4", "is_still": False, "src_in": 0.0, "dur": 10.0}],
        }
    )
    assert spec.bgm_in_s == pytest.approx(180.105)
    assert spec.bgm_tracks[0].bgm_in_s == pytest.approx(180.105)

    streamed_credit = format_music_credit("matched_ride_music/Lynyrd_Skynyrd_-_Simple_Man.mp3")
    assert streamed_credit == '"Simple Man" by Lynyrd Skynyrd'

    two_phase = compute_timeline_bgm_sync_plan(
        bgm_relpath=rel_track,
        timeline_cut_start_s=118.600,
        cut_src_in_s=7.200,
        song_offset_at_clip_zero_s=291.503,
        song_duration_s=358.725,
        timeline_total_dur_s=145.300,
        fallback_intro_bgm="personal_music/AC_DC/The Razors Edge/01 Thunderstruck.mp3",
        phase2_handoff_s=89.100,
        phase1_bgm_in_s=4.100,
    )
    assert two_phase["mode"] == "two_phase_chapter_lock"
    assert len(two_phase["bgm_tracks"]) == 2
    assert two_phase["bgm_tracks"][0]["bgm_in_s"] == pytest.approx(4.100)
    assert two_phase["bgm_tracks"][1]["start_s"] == pytest.approx(88.200)
    assert two_phase["bgm_tracks"][1]["bgm_in_s"] == pytest.approx(268.303)

    bar_interject = compute_scene_interject_bgm_plan(
        matched_bgm_relpath="personal_music/ABBA/Gold/02 Voulez-Vous.mp3",
        scene_start_s=40.0,
        scene_end_s=80.0,
        anchor_cut_timeline_start_s=45.0,
        anchor_cut_src_in_s=3.0,
        song_offset_at_clip_zero_s=60.0,
        timeline_total_dur_s=150.0,
        surrounding_bgm_relpath="03_Audio_Library/01_Curated_BGM/04_Warm_Social_And_Retro/085bpm_WarmChillhop_Snails_Creatormix.mp3",
    )
    assert bar_interject["mode"] == "scene_interject_lock"
    assert len(bar_interject["bgm_tracks"]) == 3
    assert bar_interject["bgm_tracks"][1]["file"] == "personal_music/ABBA/Gold/02 Voulez-Vous.mp3"
    assert bar_interject["bgm_tracks"][1]["bgm_in_s"] == pytest.approx(57.100)


def test_all_skill_scripts_are_thin_shims_and_legacy_v1_removed() -> None:
    root = get_studio_root()
    skills_dir = root / ".agents" / "skills"
    assert not (skills_dir / "publish-youtube/scripts/upload_youtube_studio_chrome.py").exists()
    assert not (skills_dir / "publish-youtube/scripts/extract_facebook_stills.py").exists()

    scripts = sorted(skills_dir.glob("*/scripts/*.py"))
    assert len(scripts) == 23
    for script in scripts:
        txt = script.read_text(encoding="utf-8")
        lines = txt.splitlines()
        assert len(lines) <= 40, f"{script} exceeds 40-line thin shim limit ({len(lines)} lines)"
        assert "/Users/" not in txt, f"Hardcoded /Users/ path in {script}"
        assert "/Volumes/" not in txt, f"Hardcoded /Volumes/ path in {script}"
        assert "/opt/homebrew" not in txt, f"Hardcoded /opt/homebrew path in {script}"
        assert "agvs_core." in txt, f"Shim {script} does not delegate to agvs_core"
