"""Contract tests for all 5 AGVS publishing topologies + pre-render `.fcproj` & post-export `.mp4` QA gates."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import agvs_core.youtube_pub as yp
from agvs_core.export_cleanup import _is_flickr_explicitly_skipped
from agvs_core.export_qa import (
    ExportVerificationError,
    install_git_pre_commit_hook,
    verify_exported_edition_mp4,
    verify_fcproj_before_render,
    verify_localized_pair_visual_divergence,
)
from agvs_core.timeline_builder import (
    build_edition_export_plan,
    resolve_effective_edition_visual_mode,
    should_render_secondary_ru_edition,
)


@pytest.mark.parametrize(
    "topology,prim_lang,pub_mode,flickr_pub,rel_tier,has_ru_fcproj,avail_audio,exp_mode,exp_renders,exp_flickr_skipped",
    [
        # 1. Single-language English (`en_only`)
        (
            "en_only",
            "en",
            "en_only",
            "skip",
            "main_feature",
            False,
            ("en",),
            "universal_4k_remux",
            [("en", (3840, 2160))],
            True,
        ),
        # 2. Everyday Default (`option_a`: 4K EN YouTube + 1080p RU Flickr)
        (
            "option_a",
            "en",
            "option_a",
            "ru_1080p",
            "main_feature",
            True,
            ("en", "ru"),
            "localized_flickr_1080p",
            [("en", (3840, 2160)), ("ru", (1920, 1080))],
            False,
        ),
        # 3. Director's Cut / Milestone (`option_b`: Dual 4K EN + 4K RU YouTube, Flickr dropped)
        (
            "option_b",
            "en",
            "option_b",
            "skip",
            "main_feature",
            True,
            ("en", "ru"),
            "localized_4k_render",
            [("en", (3840, 2160)), ("ru", (3840, 2160))],
            True,
        ),
        # 4. Single-Edition Russian-Primary Vlog (Dec 27 topology: `primary_language: "ru"`, 4K `_RU.fcproj` only)
        (
            "ru_primary_single",
            "ru",
            "option_a",
            "ru_1080p",
            "main_feature",
            True,
            ("ru",),
            "localized_4k_render",
            [("ru", (3840, 2160))],
            False,
        ),
        # 5. Companion English Strava Cut / Lab Exercise (`strava_cut`: 4K EN only, zero secondary RU render)
        (
            "strava_cut",
            "en",
            "en_only",
            "skip",
            "lab_exercise",
            False,
            ("en",),
            "universal_4k_remux",
            [("en", (3840, 2160))],
            True,
        ),
    ],
)
def test_five_publishing_topologies_contract(
    tmp_path: Path,
    topology: str,
    prim_lang: str,
    pub_mode: str,
    flickr_pub: str,
    rel_tier: str,
    has_ru_fcproj: bool,
    avail_audio: tuple[str, ...],
    exp_mode: str,
    exp_renders: list[tuple[str, tuple[int, int]]],
    exp_flickr_skipped: bool,
) -> None:
    proj_dir = tmp_path / "04_Project_Catalog" / "2026" / f"2026-12-28_{topology}"
    exports_dir = tmp_path / "Exports" / "2026"
    proj_dir.mkdir(parents=True)
    exports_dir.mkdir(parents=True)

    sb_lines = [
        f"# Storyboard: {proj_dir.name}",
        "## 5. Production & YouTube Publishing Spec",
        "```yaml",
        f'primary_audio_language: "{prim_lang}"',
        f'publishing_mode: "{pub_mode}"',
        f'flickr_publishing: "{flickr_pub}"',
        f'release_tier: "{rel_tier}"',
        "```",
    ]
    (proj_dir / "Storyboard.md").write_text("\n".join(sb_lines), encoding="utf-8")
    (proj_dir / f"{proj_dir.name}.fcproj").write_text("{}", encoding="utf-8")
    if has_ru_fcproj:
        (proj_dir / f"{proj_dir.name}_RU.fcproj").write_text("{}", encoding="utf-8")

    spec: dict[str, Any] = {
        "primary_language": prim_lang,
        "publishing_mode": pub_mode,
        "flickr_publishing": flickr_pub,
        "release_tier": rel_tier,
    }
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")

    eff_mode = resolve_effective_edition_visual_mode(proj_dir, spec)
    assert eff_mode == exp_mode, f"{topology}: expected mode {exp_mode}, got {eff_mode}"

    if topology in ("en_only", "strava_cut"):
        assert should_render_secondary_ru_edition(proj_dir, spec) is False

    plan = build_edition_export_plan(
        proj_dir=proj_dir,
        exports_dir=exports_dir,
        edition_visual_mode=eff_mode,
        available_audio_langs=avail_audio,
    )
    actual_renders = [(r["edition"], tuple(r["resolution"])) for r in plan["filmcraft_renders"]]
    assert actual_renders == exp_renders, f"{topology}: expected renders {exp_renders}, got {actual_renders}"

    for remux in plan["ffmpeg_remuxes"]:
        ed = remux["edition"]
        cmd_str = " ".join(remux["cmd"])
        exp_vis = ed if (eff_mode in ("localized_4k_render", "localized_flickr_1080p") and ed in ("ru", "es")) else "en"
        assert f"agvs_visual_edition={exp_vis};agvs_audio_edition={ed};agvs_export_mode={eff_mode}" in cmd_str

    assert _is_flickr_explicitly_skipped(proj_dir, {}) is exp_flickr_skipped

    # Verify YouTube single-upload video path resolution never picks English `<proj>.mp4` on `ru_primary_single`
    en_out = exports_dir / f"{proj_dir.name}.mp4"
    ru_out = exports_dir / f"{proj_dir.name}_RU.mp4"
    en_out.write_bytes(b"en" * 600)
    if "ru" in avail_audio:
        ru_out.write_bytes(b"ru" * 600)
    meta_p = proj_dir / "youtube_metadata.json"
    meta_obj = {
        "video_file": en_out.name,
        "default_language": prim_lang,
        "default_audio_language": prim_lang,
    }
    meta_p.write_text(json.dumps(meta_obj), encoding="utf-8")
    resolved_mp4 = yp.resolve_edition_matched_video_path(meta_p, {**meta_obj, "video_file": str(en_out)})
    if prim_lang == "ru":
        assert resolved_mp4 == ru_out
    else:
        assert resolved_mp4 == en_out


def test_verify_fcproj_before_render_catches_offline_media_bookends_hud_and_mixed_cards(tmp_path: Path) -> None:
    ov_dir = tmp_path / "overlays"
    hud_en = ov_dir / "live_hud"
    hud_ru = ov_dir / "live_hud_ru"
    hud_en.mkdir(parents=True)
    hud_ru.mkdir(parents=True)

    clip = tmp_path / "DJI_0001.MP4"
    bk_en = ov_dir / "bookend_intro_4K.mp4"
    bk_ru = ov_dir / "bookend_intro_4K_RU.mp4"
    h_en = hud_en / "hud_0010_br.png"
    h_ru = hud_ru / "hud_0010_br.png"
    card_en = ov_dir / "char_01_nina.png"
    card_ru = ov_dir / "char_01_nina_RU.png"
    sub_bilingual = ov_dir / "sub_01_ru_en.png"

    for f in (clip, bk_en, bk_ru, h_en, h_ru, card_en, card_ru, sub_bilingual):
        f.write_bytes(b"ok" * 50)

    def _write_fcproj(name: str, paths: list[Path]) -> Path:
        fp = tmp_path / name
        doc = {
            "project": {
                "name": fp.stem,
                "saved_media_paths": {str(i): {"media": str(p)} for i, p in enumerate(paths, 1)},
            }
        }
        fp.write_text(json.dumps(doc), encoding="utf-8")
        return fp

    # 1. Valid EN & valid RU `.fcproj` pass cleanly
    en_ok = _write_fcproj("ride.fcproj", [clip, bk_en, h_en, card_en, sub_bilingual])
    ru_ok = _write_fcproj("ride_RU.fcproj", [clip, bk_ru, h_ru, card_ru])
    assert verify_fcproj_before_render(en_ok, "en")["edition"] == "en"
    assert verify_fcproj_before_render(ru_ok, "ru")["edition"] == "ru"

    # 2. Missing/offline media file blocked immediately
    missing_fc = _write_fcproj("offline.fcproj", [clip, tmp_path / "MISSING_CLIP.MP4", bk_en])
    with pytest.raises(ExportVerificationError, match="Pre-render offline media blocked"):
        verify_fcproj_before_render(missing_fc, "en")

    # 3. English bookend inside `_RU.fcproj` blocked
    bad_ru_bk = _write_fcproj("bad_bk_RU.fcproj", [clip, bk_en, h_ru, card_ru])
    with pytest.raises(ExportVerificationError, match="Bookend language mismatch"):
        verify_fcproj_before_render(bad_ru_bk, "ru")

    # 4. Imperial `live_hud/` inside `_RU.fcproj` blocked
    bad_ru_hud = _write_fcproj("bad_hud_RU.fcproj", [clip, bk_ru, h_en, card_ru])
    with pytest.raises(ExportVerificationError, match="HUD units mismatch"):
        verify_fcproj_before_render(bad_ru_hud, "ru")

    # 5. Unlocalized English `char_01_nina.png` inside `_RU.fcproj` when `char_01_nina_RU.png` exists -> blocked!
    mixed_ru_cards = _write_fcproj("mixed_RU.fcproj", [clip, bk_ru, h_ru, card_en])
    with pytest.raises(ExportVerificationError, match="Mixed-language V2 card leak"):
        verify_fcproj_before_render(mixed_ru_cards, "ru")

    # 6. Russian `char_01_nina_RU.png` inside English `.fcproj` -> blocked!
    mixed_en_cards = _write_fcproj("mixed_en.fcproj", [clip, bk_en, h_en, card_ru])
    with pytest.raises(ExportVerificationError, match="Mixed-language V2 card leak"):
        verify_fcproj_before_render(mixed_en_cards, "en")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for post-export stream QA test")
def test_verify_exported_edition_mp4_catches_silent_audio_black_frames_and_identical_visuals(tmp_path: Path) -> None:
    def _encode_sample(
        out_p: Path,
        *,
        v_filter: str,
        silent: bool = False,
        a_lang: str = "eng",
        vis_ed: str = "en",
        exp_mode: str = "localized_4k_render",
        dur_s: float = 2.4,
    ) -> Path:
        a_src = "anullsrc=r=48000:cl=stereo" if silent else "sine=frequency=440:sample_rate=48000"
        comment = f"agvs_visual_edition={vis_ed};agvs_audio_edition={a_lang[:2]};agvs_export_mode={exp_mode}"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"{v_filter}:d={dur_s}",
                "-f",
                "lavfi",
                "-i",
                f"{a_src}",
                "-t",
                f"{dur_s}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-metadata",
                f"comment={comment}",
                "-metadata:s:a:0",
                f"language={a_lang}",
                str(out_p),
            ],
            check=True,
        )
        return out_p

    # Non-uniform test patterns (gradients/testsrc) simulate real non-black bookend & ride frames
    en_good = _encode_sample(
        tmp_path / "film.mp4",
        v_filter="testsrc=size=320x180:rate=15",
        a_lang="eng",
        vis_ed="en",
    )
    ru_good = _encode_sample(
        tmp_path / "film_RU.mp4",
        v_filter="smptebars=size=320x180:rate=15",
        a_lang="rus",
        vis_ed="ru",
    )

    res_en = verify_exported_edition_mp4(en_good, "en", expected_resolution=(320, 180))
    res_ru = verify_exported_edition_mp4(ru_good, "ru", expected_resolution=(320, 180), require_localized_visuals=True)
    assert res_en["non_black_keyframes"] == 3
    assert res_ru["non_black_keyframes"] == 3
    assert verify_localized_pair_visual_divergence(en_good, ru_good, sample_sec=0.8) > 5.0

    # 1. Wrong resolution blocked
    with pytest.raises(ExportVerificationError, match="Resolution mismatch"):
        verify_exported_edition_mp4(en_good, "en", expected_resolution=(3840, 2160))

    # 2. Silent/dead audio mix blocked
    silent_mp4 = _encode_sample(
        tmp_path / "silent.mp4",
        v_filter="testsrc=size=320x180:rate=15",
        silent=True,
        a_lang="eng",
        vis_ed="en",
    )
    with pytest.raises(ExportVerificationError, match="Silent/dead audio mix"):
        verify_exported_edition_mp4(silent_mp4, "en")

    # 3. Solid black / offline-media video blocked
    black_mp4 = _encode_sample(
        tmp_path / "black.mp4",
        v_filter="color=c=black:size=320x180:rate=15",
        a_lang="eng",
        vis_ed="en",
    )
    with pytest.raises(ExportVerificationError, match="Black/unrendered video"):
        verify_exported_edition_mp4(black_mp4, "en")

    # 4. Pixel-identical localized visual stream collision blocked (`testsrc` reused for `_RU.mp4`!)
    ru_cloned_visuals = _encode_sample(
        tmp_path / "cloned_RU.mp4",
        v_filter="testsrc=size=320x180:rate=15",
        a_lang="rus",
        vis_ed="ru",
    )
    with pytest.raises(ExportVerificationError, match="Localized visual stream collision blocked"):
        verify_localized_pair_visual_divergence(en_good, ru_cloned_visuals, sample_sec=0.8)


def test_install_git_pre_commit_hook_creates_executable_pytest_gate(tmp_path: Path) -> None:
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    hook = install_git_pre_commit_hook(tmp_path)
    assert hook.exists()
    assert hook.stat().st_mode & 0o111
    body = hook.read_text(encoding="utf-8")
    assert "./.venv/bin/pytest -q" in body
    assert "AGVS pre-commit" in body

