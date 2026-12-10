"""
Offline deterministic unit tests for model-agnostic photo restoration (`agvs_core.photo_restore`,
`agvs_core.restore_cli`), declarative `TimelineSpec` / V1 `"memory_dissolve"` continuity, and `AGVSRestore.lrplugin`.
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
from pydantic import ValidationError

from agvs_core import config as agvs_config
from agvs_core.photo_restore import (
    NB3RequestConfig,
    allocate_derivative_output_paths,
    compute_restore_cache_key,
    compute_target_dimensions,
    copy_archival_exif_metadata,
    find_lightroom_restored_sibling,
    generate_vintage_story_illustration,
    outpaint_still_to_16x9,
    pad_image_for_exact_aspect,
    restore_archival_photo,
    restore_archival_photos_batch,
    select_api_image_size,
    unpad_restored_image,
    validate_thinking_level,
)
from agvs_core.restore_cli import install_lightroom_plugin, main as restore_cli_main
from agvs_core.schemas import TimelineSpec
from agvs_core.timeline_builder import (
    build_fcproj_document,
    prepare_timeline_restore_cuts,
    verify_and_repair_v1_continuity,
)


class _MockInteractionsAPI:
    def __init__(self, png_b64: str) -> None:
        self._png_b64 = png_b64
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(
            id=f"inter_{len(self.calls)}",
            status="completed",
            output_image=SimpleNamespace(data=self._png_b64, mime_type="image/png"),
        )


class _MockGenAIClient:
    def __init__(self, size: tuple[int, int] = (160, 120), color: tuple[int, int, int] = (210, 185, 155)) -> None:
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, format="PNG")
        self.interactions = _MockInteractionsAPI(base64.b64encode(buf.getvalue()).decode("utf-8"))

    @property
    def call_count(self) -> int:
        return len(self.interactions.calls)


class _NeverCallClient:
    class interactions:
        @staticmethod
        def create(**_kwargs: Any) -> Any:
            raise AssertionError("Gemini API must NOT be called when a cached asset or Lightroom sibling exists!")


def _make_sample_jpg(path: Path, size: tuple[int, int] = (160, 120), gray: int = 128) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (gray, gray, gray)).save(path, "JPEG", quality=90)
    return path


def test_thinking_level_validation_rejects_low_and_accepts_minimal_medium_high(tmp_path: Path) -> None:
    for valid in ("minimal", "medium", "high"):
        assert validate_thinking_level(valid) == valid
        assert NB3RequestConfig(thinking_level=valid).thinking_level == valid  # type: ignore[arg-type]

    for forbidden in ("low", "LOW", "ultra"):
        with pytest.raises(ValidationError):
            validate_thinking_level(forbidden)

    sample = _make_sample_jpg(tmp_path / "scan.jpg")
    with pytest.raises(ValidationError):
        restore_archival_photo(
            sample,
            output_dir=tmp_path / "out",
            thinking_level="low",  # type: ignore[arg-type]
            client=_NeverCallClient(),
            cache_dir=tmp_path / "cache",
        )


def test_sha256_content_addressed_cache_prevents_redundant_gemini_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stub exiftool subprocess for sub-10ms deterministic unit execution
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)

    scan = _make_sample_jpg(tmp_path / "P1983_07.jpg", size=(160, 120))
    cache_dir = tmp_path / "nb3_cache"
    out_dir_1 = tmp_path / "out1"
    out_dir_2 = tmp_path / "out2"
    mock_client = _MockGenAIClient(size=(160, 120))

    res1 = restore_archival_photo(
        scan,
        output_dir=out_dir_1,
        mode="restore_and_colorize",
        era_hint="1983   Institute   classmates",
        target_resolution="match_source",
        client=mock_client,
        cache_dir=cache_dir,
    )
    assert len(res1) == 1
    assert res1[0].name == "P1983_07-01.jpg"
    assert res1[0].exists()
    assert mock_client.call_count == 1
    assert mock_client.interactions.calls[0]["generation_config"] == {"thinking_level": "medium"}
    assert mock_client.interactions.calls[0]["timeout"] >= 300.0

    # Re-running with normalized prompt whitespace hits SHA-256 disk cache with ZERO new API calls
    res2 = restore_archival_photo(
        scan,
        output_dir=out_dir_2,
        mode="restore_and_colorize",
        era_hint="  1983 Institute classmates  ",
        target_resolution="match_source",
        client=_NeverCallClient(),
        cache_dir=cache_dir,
    )
    assert res2[0].name == "P1983_07-01.jpg"
    assert res2[0].exists()
    assert mock_client.call_count == 1

    # Multi-candidate naming increments sequentially (-02, -03) in out_dir_1 without model/mode coupling
    cands = restore_archival_photo(
        scan,
        output_dir=out_dir_1,
        mode="restore_only",
        num_candidates=2,
        target_resolution="match_source",
        client=mock_client,
        cache_dir=cache_dir,
    )
    assert [p.name for p in cands] == ["P1983_07-02.jpg", "P1983_07-03.jpg"]

    # If a folder already has Photoshop derivative 76xx-05-48.jpg, next allocated slot is 76xx-05-49.jpg
    ps_dir = tmp_path / "ps_folder"
    _make_sample_jpg(ps_dir / "76xx-05.jpg")
    _make_sample_jpg(ps_dir / "76xx-05-48.jpg")
    next_paths = allocate_derivative_output_paths(ps_dir, "76xx-05", ext="jpg", count=1)
    assert [p.name for p in next_paths] == ["76xx-05-49.jpg"]

    # Model-ID separation in cache key: switching studio.conf from NB3 to NB4 produces a distinct cache key
    k_nb3 = compute_restore_cache_key(
        source_file_sha256="abc",
        mode="restore_only",
        prompt="p",
        aspect_ratio="1:1",
        resolution="match_source",
        model_id="gemini-nano-banana-3",
    )
    k_nb4 = compute_restore_cache_key(
        source_file_sha256="abc",
        mode="restore_only",
        prompt="p",
        aspect_ratio="1:1",
        resolution="match_source",
        model_id="gemini-nano-banana-4",
    )
    assert k_nb3 != k_nb4


def test_lightroom_sibling_autodiscovery_and_contiguous_memory_dissolve_timeline(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    overlays_dir = tmp_path / "overlays"
    proj_dir = tmp_path / "proj"
    for d in (raw_dir, overlays_dir, proj_dir):
        d.mkdir(parents=True)

    bw_orig = _make_sample_jpg(raw_dir / "IMG_0042.jpg", gray=110)
    _make_sample_jpg(raw_dir / "IMG_0042-01.jpg", gray=160)
    lr_latest_sibling = _make_sample_jpg(raw_dir / "IMG_0042-02.jpg", gray=185)
    (raw_dir / "clip_before.mp4").write_bytes(b"\x00" * 1024)
    (raw_dir / "clip_after.mp4").write_bytes(b"\x00" * 1024)
    (raw_dir / "bgm.mp3").write_bytes(b"\x00" * 1024)

    discovered = find_lightroom_restored_sibling(bw_orig, kind="color")
    assert discovered == lr_latest_sibling

    raw_cuts = [
        {"cut_num": 1, "source": "clip_before.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5},
        {
            "cut_num": 2,
            "source": "IMG_0042.jpg",
            "is_still": True,
            "dur": 4.2,
            "archival_treatment": "memory_dissolve",
            "era_hint": "October 1983 university dorm",
        },
        {"cut_num": 3, "source": "clip_after.mp4", "is_still": False, "src_in": 1.0, "dur": 4.0},
    ]

    prepared = prepare_timeline_restore_cuts(
        raw_cuts,
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        skip_video_encode=True,
        client=_NeverCallClient(),
        cache_dir=tmp_path / "cache",
    )
    dissolve_cut = prepared[1]
    plan = dissolve_cut["_memory_dissolve_plan"]
    assert plan["used_lightroom_sibling"] is True
    assert Path(plan["color_path"]) == lr_latest_sibling.resolve()
    assert 1.0 <= plan["hold_bw_s"] <= 1.3
    assert plan["xfade_dur_s"] == pytest.approx(1.0)
    assert plan["total_frames"] == int(round(4.2 * 30))
    assert "xfade=transition=fade:duration=1.0000" in plan["ffmpeg_filter_complex"]
    assert "zoompan=" in plan["ffmpeg_filter_complex"]
    assert dissolve_cut["is_still"] is False
    assert dissolve_cut["silent_camera_audio"] is True

    # Simulate rendered mp4 file on disk and verify 0-tick V1 continuity in FilmCraft v17 .fcproj
    Path(plan["output_mp4"]).write_bytes(b"\x00" * 2048)
    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        bgm_track=raw_dir / "bgm.mp3",
        cuts_spec=prepared,
        expanded_overlays=[],
        boosted_dialogs=[],
        sfx_cues=[],
        vo_cues=[],
        dimension_lookup=lambda _p, _s: (3840, 2160),
        duration_lookup=lambda _p: 30.0,
    )
    seq = doc["project"]["items"][str(doc["view"]["active_sequence"])]["kind"]["Sequence"]
    assert verify_and_repair_v1_continuity(seq) == 0
    v1_items = seq["video_tracks"][0]["items"]
    assert len(v1_items) == 3
    assert v1_items[0]["start"] == 0
    for idx in range(len(v1_items) - 1):
        assert v1_items[idx]["start"] + v1_items[idx]["duration"] == v1_items[idx + 1]["start"]

    # Synthesized memory_dissolve video must not leak silent/dummy camera audio onto A1
    a1_names = [it["name"] for it in seq["audio_tracks"][0]["items"]]
    assert a1_names == ["clip_before.mp4", "clip_after.mp4"]


def test_declarative_schema_outpaint_and_vintage_illustration_with_pii_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)

    spec = TimelineSpec.model_validate(
        {
            "project_name": "2026-12-08_Reunion_Test",
            "bgm_track": "03_Audio_Library/01_Curated_BGM/04_Warm_Social_And_Retro/085bpm_WarmChillhop_Snails_Creatormix.mp3",
            "cuts": [
                {
                    "cut_num": 1,
                    "source": "IMG_1982.jpg",
                    "is_still": True,
                    "dur": 4.5,
                    "archival_treatment": "memory_dissolve",
                    "outpaint_16x9": True,
                    "nb3_era_hint": "1982 student reunion",
                },
                {
                    "cut_num": 2,
                    "source": "nb3_plane_jacket.jpg",
                    "is_still": True,
                    "dur": 4.0,
                    "conceptual_illustration": {
                        "prompt": "Cutaway overhead airliner luggage bin with a folded cycling wind jacket",
                        "era_or_style": "Mediterranean travel sketchbook",
                    },
                },
            ],
        }
    )
    assert spec.cuts[0].archival_treatment == "memory_dissolve"
    assert spec.cuts[0].outpaint_16x9 is True
    assert spec.cuts[1].conceptual_illustration is not None
    assert spec.cuts[1].conceptual_illustration.stamp_label == "AGVS ILLUSTRATED RECONSTRUCTION"

    # Permanent Residence Privacy Law enforced on conceptual_illustration prompts
    with pytest.raises(ValidationError, match="Privacy Law Violation"):
        TimelineSpec.model_validate(
            {
                "project_name": "2026-12-08_PII_Reject",
                "cuts": [
                    {
                        "cut_num": 1,
                        "source": "nb3_bad.jpg",
                        "is_still": True,
                        "dur": 3.0,
                        "conceptual_illustration": {"prompt": "Leaving Doyle St Unit #373 at dawn"},
                    }
                ],
            }
        )

    mock_client = _MockGenAIClient(size=(320, 180))
    illust_out = tmp_path / "illust.jpg"
    saved = generate_vintage_story_illustration(
        prompt="Cutaway overhead cabin bin with cycling jacket",
        output_path=illust_out,
        client=mock_client,
        cache_dir=tmp_path / "cache",
    )
    assert saved.exists()
    with Image.open(saved) as im:
        assert im.size == (3840, 2160)
    sent_prompt = mock_client.interactions.calls[-1]["input"]
    assert "#F2ECE1" in sent_prompt and "#B83A2A" in sent_prompt and "#2D6A4F" in sent_prompt

    portrait_still = _make_sample_jpg(tmp_path / "portrait_scan.jpg", size=(90, 140))
    outpainted = outpaint_still_to_16x9(
        portrait_still,
        output_path=tmp_path / "portrait_scan_NB3_16x9.jpg",
        client=mock_client,
        cache_dir=tmp_path / "cache",
    )
    assert isinstance(outpainted, Path) and outpainted.exists()
    with Image.open(outpainted) as im_op:
        assert im_op.size == (3840, 2160)


def test_macos_gui_key_resolution_and_cli_json_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(agvs_config, "STUDIO_ROOT", tmp_path)

    def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        if "find-generic-password" in cmd:
            return SimpleNamespace(returncode=0, stdout="AIzaSyMockKeyFromMacOSKeychain999\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr("agvs_core.config.subprocess.run", _fake_run)
    resolved_key = agvs_config.get_gemini_api_key(allow_keychain=True, allow_op_fallback=False)
    assert resolved_key == "AIzaSyMockKeyFromMacOSKeychain999"

    temp_export = _make_sample_jpg(tmp_path / "lr_temp" / "developed.jpg", size=(120, 90))
    orig_raw = _make_sample_jpg(tmp_path / "catalog_folder" / "SCAN_1981_04.jpg", size=(120, 90))
    mock_client = _MockGenAIClient(size=(120, 90))
    monkeypatch.setenv("AGVS_NB3_CACHE_DIR", str(tmp_path / "cli_cache"))

    capsys_buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", capsys_buf)
    rc = restore_cli_main(
        [
            "restore",
            "--input",
            str(temp_export),
            "--original-source",
            str(orig_raw),
            "--output-dir",
            str(orig_raw.parent),
            "--mode",
            "restore_and_colorize",
            "--resolution",
            "match_source",
            "--json",
        ],
        client=mock_client,
    )
    assert rc == 0
    payload = json.loads(capsys_buf.getvalue().strip())
    assert payload["status"] == "ok"
    assert payload["outputs"] == [str(orig_raw.parent / "SCAN_1981_04-01.jpg")]
    assert Path(payload["outputs"][0]).exists()


def test_non_standard_scan_aspect_padding_prevents_face_stretching() -> None:
    """
    Regression test for 855x912 (0.9375) and 777x1020 (0.7618) archival scans:
    Padding to an exact rational grid (1:1 or 3:4) before NB3 and unpadding fractionally after
    must preserve an embedded square fiducial at 1:1 aspect ratio with zero horizontal/vertical stretch.
    """
    from PIL import ImageDraw

    for src_w, src_h, expected_grid in ((855, 912, "1:1"), (777, 1020, "3:4")):
        src_im = Image.new("RGB", (src_w, src_h), (40, 40, 40))
        draw = ImageDraw.Draw(src_im)
        # Draw an exact 300x300 square fiducial ("face") in the center of the non-standard scan
        cx, cy = src_w // 2, src_h // 2
        draw.rectangle([cx - 150, cy - 150, cx + 149, cy + 149], fill=(240, 240, 240))

        padded_im, aspect_label, pad_dims, crop_fracs = pad_image_for_exact_aspect(src_im)
        assert aspect_label == expected_grid

        # Simulate Nano Banana 3 generating a 2K output at that exact aspect ratio (e.g. 2048x2048 or 1752x2336)
        sim_api_size = (2048, 2048) if expected_grid == "1:1" else (1752, 2336)
        sim_gen = padded_im.resize(sim_api_size, Image.Resampling.BILINEAR)

        restored = unpad_restored_image(sim_gen, pad_dims, crop_fracs, (src_w, src_h))
        assert restored.size == (src_w, src_h)

        # Measure bounding box of bright fiducial square in restored output — must still be ~300x300 (zero stretch!)
        mask = restored.convert("L").point(lambda p: 255 if p > 150 else 0)
        bbox = mask.getbbox()
        assert bbox is not None
        fid_w = bbox[2] - bbox[0]
        fid_h = bbox[3] - bbox[1]
        assert abs(fid_w - 300) <= 2 and abs(fid_h - 300) <= 2, f"Fiducial stretched: {fid_w}x{fid_h} != 300x300"


def test_exif_preserved_filename_and_restoration_modify_date(tmp_path: Path) -> None:
    import datetime as dt

    exiftool_bin = agvs_config.find_binary("exiftool", required=False)
    if not exiftool_bin:
        pytest.skip("exiftool not installed")

    orig = _make_sample_jpg(tmp_path / "76xx-05.jpg", size=(80, 90))
    derived = _make_sample_jpg(tmp_path / "76xx-05_NB3_Color.jpg", size=(80, 90))
    subprocess.run(
        [
            exiftool_bin,
            "-overwrite_original",
            "-DateTimeOriginal=1975:03:08 00:14:34",
            "-Keywords=_AGVS_Stacked_Original",
            "-Keywords=institute-40",
            str(orig),
        ],
        check=True,
        capture_output=True,
    )

    fixed_now = dt.datetime(2026, 12, 9, 13, 21, 0, tzinfo=dt.timezone(dt.timedelta(hours=-8)))
    assert copy_archival_exif_metadata(orig, derived, restored_at=fixed_now) is True

    raw = subprocess.check_output(
        [
            exiftool_bin,
            "-j",
            "-PreservedFileName",
            "-DateTimeOriginal",
            "-IFD0:ModifyDate",
            "-Keywords",
            str(derived),
        ],
        text=True,
    )
    meta = json.loads(raw)[0]
    assert meta.get("PreservedFileName") == "76xx-05.jpg"
    assert meta.get("DateTimeOriginal") == "1975:03:08 00:14:34"
    assert meta.get("ModifyDate") == "2026:12:09 13:21:00"
    kws = meta.get("Keywords")
    kw_list = kws if isinstance(kws, list) else ([kws] if kws else [])
    assert "institute-40" in kw_list
    assert "_AGVS_Stacked_Original" not in kw_list

    # Second-generation restore from 76xx-05-01.jpg must trace back to root 76xx-05.jpg (not 76xx-05-01.jpg)
    from agvs_core.photo_restore import resolve_root_original_source

    derived_seq1 = tmp_path / "76xx-05-01.jpg"
    derived.rename(derived_seq1)
    assert resolve_root_original_source(derived_seq1, tmp_path) == ("76xx-05.jpg", "76xx-05")
    derived_seq2 = _make_sample_jpg(tmp_path / "76xx-05-02.jpg", size=(80, 90))
    assert copy_archival_exif_metadata(derived_seq1, derived_seq2, restored_at=fixed_now) is True
    raw2 = subprocess.check_output(
        [exiftool_bin, "-j", "-PreservedFileName", str(derived_seq2)],
        text=True,
    )
    assert json.loads(raw2)[0].get("PreservedFileName") == "76xx-05.jpg"


def test_lightroom_plugin_structure_zero_secrets_zero_abs_paths_and_luac_syntax(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = agvs_config.get_studio_root()
    plugin_dir = root / "lr_plugins" / "AGVSRestore.lrplugin"
    required_lua = (
        "Info.lua",
        "BridgeUtils.lua",
        "MetadataDefinition.lua",
        "Tagset.lua",
        "RestoreDialog.lua",
        "RestoreMenuItem.lua",
        "SyncStackMenuItem.lua",
        "PluginInfoProvider.lua",
    )
    for fname in required_lua:
        assert (plugin_dir / fname).is_file(), f"Missing {fname} in AGVSRestore.lrplugin"

    luac_bin = agvs_config.find_binary("luac", required=False)
    forbidden_tokens = ("/" + "Users/", "/" + "Volumes/", "/opt/" + "homebrew", "AIzaSy", "Nano Banana 3")

    for lua_file in sorted(plugin_dir.glob("*.lua")):
        txt = lua_file.read_text(encoding="utf-8")
        for bad in forbidden_tokens:
            assert bad not in txt, f"Forbidden hardcoded path/secret/model token {bad!r} in {lua_file.name}"
        if luac_bin:
            res = subprocess.run([luac_bin, "-p", str(lua_file)], capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"luac syntax check failed on {lua_file.name}: {res.stderr}"

    pyproject_txt = (root / "pyproject.toml").read_text(encoding="utf-8")
    for bad in ("/" + "Users/", "/" + "Volumes/", "nb3"):
        assert bad not in pyproject_txt, f"Forbidden hardcoded path/model {bad!r} in pyproject.toml"
    assert 'agvs-restore = "agvs_core.restore_cli:main"' in pyproject_txt

    # Ensure zero hardcoded *nb3* filenames remain in agvs_core, skills, or tests
    for sub in ("agvs_core", ".agents/skills", "tests"):
        leaked = [p.name for p in (root / sub).rglob("*.py") if "nb3" in p.name.lower()]
        assert not leaked, f"Model-hardcoded filename(s) found under {sub}: {leaked}"

    restore_menu_txt = (plugin_dir / "RestoreMenuItem.lua").read_text(encoding="utf-8")
    assert '["_agvs_stacked_original"] = true' in restore_menu_txt
    assert "addedPhoto:removeKeyword(hiddenOrigKw)" in restore_menu_txt

    # Verify idempotent installer in isolated temp Modules directory (defaults to real local directory copy)
    fake_bridge = tmp_path / "lr_plugin_bridge.json"
    monkeypatch.setattr("agvs_core.restore_cli.get_local_lr_plugin_bridge_file", lambda: fake_bridge)
    inst_info = install_lightroom_plugin(modules_dir=tmp_path / "Modules")
    installed_path = Path(inst_info["installed_path"])
    assert installed_path.is_dir() and not installed_path.is_symlink()
    assert (installed_path / "Info.lua").exists()
    assert (installed_path / "MetadataDefinition.lua").exists()
    assert (installed_path / "Tagset.lua").exists()
    assert fake_bridge.exists()

    inst_sym = install_lightroom_plugin(modules_dir=tmp_path / "ModulesSym", copy_files=False)
    assert Path(inst_sym["installed_path"]).is_symlink()


def test_multi_photo_wardrobe_continuity_reference_images_and_cache_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)
    target_bw = _make_sample_jpg(tmp_path / "7503-trip-21.jpg", size=(120, 120), gray=90)
    ref_color = _make_sample_jpg(tmp_path / "7503-trip-23-01.jpg", size=(100, 150), gray=60)
    cache_dir = tmp_path / "cache"
    mock_client = _MockGenAIClient(size=(120, 120))

    # 1. Isolated restore (no reference)
    out1 = restore_archival_photo(
        target_bw,
        output_dir=tmp_path,
        mode="restore_and_colorize",
        target_resolution="match_source",
        client=mock_client,
        cache_dir=cache_dir,
    )
    assert len(mock_client.interactions.calls) == 1
    assert out1[0].name == "7503-trip-21-01.jpg"

    # 2. Same photo WITH reference_image_paths must bypass isolated cache, pass 2 images (ref + target), and allocate -02
    out2 = restore_archival_photo(
        target_bw,
        output_dir=tmp_path,
        mode="restore_and_colorize",
        target_resolution="match_source",
        reference_image_paths=[ref_color],
        client=mock_client,
        cache_dir=cache_dir,
    )
    assert len(mock_client.interactions.calls) == 2
    assert out2[0].name == "7503-trip-21-02.jpg"
    second_call_inputs = mock_client.interactions.calls[1]["input"]
    img_blocks = [item for item in second_call_inputs if isinstance(item, dict) and item.get("type") == "image"]
    text_blocks = " ".join(
        item.get("text", "") for item in second_call_inputs if isinstance(item, dict) and item.get("type") == "text"
    )
    assert len(img_blocks) == 2
    assert "MULTI-PHOTO EVENT & WARDROBE COLOR CONTINUITY" in text_blocks


def test_smart_1k_2k_4k_api_resolution_tiering_and_2k_cap_cache_sharing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)

    # 1. Pure tier selection matrix
    assert select_api_image_size((703, 908), "match_source") == "1K"
    assert select_api_image_size((1280, 960), "match_source") == "1K"
    assert select_api_image_size((1281, 960), "match_source") == "2K"
    assert select_api_image_size((2200, 1650), "match_source") == "2K"
    assert select_api_image_size((2560, 1920), "match_source") == "2K"
    assert select_api_image_size((2561, 1920), "match_source") == "4K"

    # 2K-capped match_source keeps 1:1 dimensions but never bills 4K even on 3600px flatbed scans
    assert select_api_image_size((900, 700), "match_source_2k_cap") == "1K"
    assert select_api_image_size((3600, 2700), "match_source_2k_cap") == "2K"
    assert compute_target_dimensions(3600, 2700, "match_source_2k_cap") == (3600, 2700)
    assert compute_target_dimensions(2000, 1500, "1K") == (1024, 768)
    assert select_api_image_size((1024, 768), "1K") == "1K"

    # 2. End-to-end call verification & cache sharing between match_source and match_source_2k_cap (<=2560px)
    small_scan = _make_sample_jpg(tmp_path / "7503-small.jpg", size=(703, 908))
    cache_dir = tmp_path / "tier_cache"
    mock_client = _MockGenAIClient(size=(896, 1200))

    out_a = restore_archival_photo(
        small_scan,
        output_dir=tmp_path / "out_a",
        target_resolution="match_source",
        thinking_level="minimal",
        client=mock_client,
        cache_dir=cache_dir,
    )
    assert mock_client.call_count == 1
    assert mock_client.interactions.calls[0]["response_format"]["image_size"] == "1K"
    with Image.open(out_a[0]) as im_a:
        assert im_a.size == (703, 908)

    # Re-running under match_source_2k_cap reuses the exact same SHA-256 cached restoration
    out_b = restore_archival_photo(
        small_scan,
        output_dir=tmp_path / "out_b",
        target_resolution="match_source_2k_cap",
        thinking_level="minimal",
        client=_NeverCallClient(),
        cache_dir=cache_dir,
    )
    assert out_b[0].exists()
    with Image.open(out_b[0]) as im_b:
        assert im_b.size == (703, 908)


class _MockBatchFilesAndJobsClient:
    """Deterministic offline mock of `google-genai` Files API + Batch API (`files.upload`, `batches.create`, `files.download`)."""

    def __init__(self, *, blocked_keys: set[str] | None = None, cancel_on_poll: Path | None = None) -> None:
        self.blocked_keys = blocked_keys or set()
        self.cancel_on_poll = cancel_on_poll
        self.uploaded_jsonl_rows: list[dict[str, Any]] = []
        self.deleted_files: list[str] = []
        self.deleted_batches: list[str] = []
        self.canceled_batches: list[str] = []
        self._result_jsonl = ""
        self._polls = 0
        self._state = "JOB_STATE_PENDING"
        self.files = self
        self.batches = self

    def upload(self, *, file: str, config: Any = None) -> Any:
        rows = [json.loads(line) for line in Path(file).read_text(encoding="utf-8").splitlines() if line.strip()]
        self.uploaded_jsonl_rows.extend(rows)
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (140, 170, 120)).save(buf, format="JPEG", quality=92)
        b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

        out_lines: list[str] = []
        for r in rows:
            k = r["key"]
            if k in self.blocked_keys:
                out_lines.append(
                    json.dumps(
                        {
                            "key": k,
                            "error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "prohibited_content"},
                        }
                    )
                )
            else:
                out_lines.append(
                    json.dumps(
                        {
                            "key": k,
                            "response": {
                                "candidates": [
                                    {
                                        "content": {
                                            "parts": [
                                                {"inlineData": {"mimeType": "image/jpeg", "data": b64_img}}
                                            ]
                                        }
                                    }
                                ]
                            },
                        }
                    )
                )
        self._result_jsonl = "\n".join(out_lines) + "\n"
        return SimpleNamespace(name="files/mock_input_123")

    def create(self, *, model: str, src: str, config: Any = None) -> Any:
        assert src == "files/mock_input_123"
        self._polls = 0
        self._state = "JOB_STATE_RUNNING"
        return SimpleNamespace(name="batches/mock_job_456", state=SimpleNamespace(name=self._state), dest=None)

    def get(self, *, name: str) -> Any:
        self._polls += 1
        if self.cancel_on_poll is not None:
            self.cancel_on_poll.write_text("1", encoding="utf-8")
            return SimpleNamespace(name=name, state=SimpleNamespace(name="JOB_STATE_RUNNING"), dest=None)
        self._state = "JOB_STATE_SUCCEEDED"
        return SimpleNamespace(
            name=name,
            state=SimpleNamespace(name=self._state),
            dest=SimpleNamespace(file_name="files/batch_result_handle_long_id", inlined_responses=None),
        )

    def download(self, *, file: str) -> bytes:
        assert file == "files/batch_result_handle_long_id"
        return self._result_jsonl.encode("utf-8")

    def cancel(self, *, name: str) -> None:
        self.canceled_batches.append(name)

    def delete(self, *, name: str) -> None:
        if name.startswith("files/"):
            self.deleted_files.append(name)
        else:
            self.deleted_batches.append(name)


def test_gemini_batch_api_50pct_discount_pipeline_cache_isolation_and_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agvs_core.photo_restore.copy_archival_exif_metadata", lambda *_a, **_kw: True)
    cache_dir = tmp_path / "batch_cache"
    monkeypatch.setenv("AGVS_NB3_CACHE_DIR", str(cache_dir))

    folder = tmp_path / "1985_era"
    p1 = _make_sample_jpg(folder / "85oct-01.jpg", size=(800, 600), gray=100)
    p2_blocked = _make_sample_jpg(folder / "85oct-02.jpg", size=(800, 600), gray=115)
    p3 = _make_sample_jpg(folder / "85oct-03.jpg", size=(2200, 1650), gray=130)
    ref_anchor = _make_sample_jpg(folder / "85oct-00-01.jpg", size=(400, 300), gray=75)

    status_file = tmp_path / "batch_status.json"
    batch_client = _MockBatchFilesAndJobsClient(blocked_keys={"item_1_cand_0"})

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "item_id": "id_1",
                        "source_path": str(p1),
                        "original_metadata_source": str(p1),
                        "output_dir": str(folder),
                        "mode": "restore_and_colorize",
                        "target_resolution": "match_source",
                        "thinking_level": "minimal",
                        "reference_image_paths": [str(ref_anchor)],
                    },
                    {
                        "item_id": "id_2",
                        "source_path": str(p2_blocked),
                        "original_metadata_source": str(p2_blocked),
                        "output_dir": str(folder),
                        "mode": "restore_and_colorize",
                        "target_resolution": "match_source",
                        "thinking_level": "minimal",
                    },
                    {
                        "item_id": "id_3",
                        "source_path": str(p3),
                        "original_metadata_source": str(p3),
                        "output_dir": str(folder),
                        "mode": "restore_only",
                        "target_resolution": "match_source",
                        "thinking_level": "minimal",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    out_buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", out_buf)
    rc = restore_cli_main(
        [
            "restore",
            "--batch-manifest",
            str(manifest_path),
            "--status-file",
            str(status_file),
            "--poll-interval",
            "0.01",
            "--json",
        ],
        client=batch_client,
    )
    assert rc == 0
    res = json.loads(out_buf.getvalue().strip())
    assert res["status"] == "ok"
    assert res["batch_api"] is True
    assert res["succeeded_items"] == 2
    assert res["failed_items"] == 1
    assert len(batch_client.uploaded_jsonl_rows) == 3

    # Verify smart tiering inside Batch API JSONL: 800x600 -> 1K, 2200x1650 -> 2K (NOT 4K!)
    row0_cfg = batch_client.uploaded_jsonl_rows[0]["request"]["generationConfig"]
    row2_cfg = batch_client.uploaded_jsonl_rows[2]["request"]["generationConfig"]
    assert row0_cfg["imageConfig"]["imageSize"] == "1K"
    assert row0_cfg["thinkingConfig"]["thinkingLevel"] == "MINIMAL"
    assert row2_cfg["imageConfig"]["imageSize"] == "2K"

    # Verify per-item isolation & cleanup
    assert res["items"][0]["status"] == "ok"
    assert Path(res["items"][0]["outputs"][0]).name == "85oct-01-01.jpg"
    assert res["items"][1]["status"] == "error"
    assert "prohibited_content" in (res["items"][1]["error"] or "")
    assert res["items"][2]["status"] == "ok"
    assert Path(res["items"][2]["outputs"][0]).name == "85oct-03-01.jpg"
    with Image.open(res["items"][2]["outputs"][0]) as im3:
        assert im3.size == (2200, 1650)
    assert batch_client.deleted_files == ["files/mock_input_123"]
    assert batch_client.deleted_batches == ["batches/mock_job_456"]
    assert status_file.exists()

    # Re-running the two succeeded items via Batch API hits the SHA-256 disk cache with ZERO new cloud calls
    cached_res = restore_archival_photos_batch(
        [
            {
                "item_id": "id_1_cached",
                "source_path": str(p1),
                "output_dir": str(tmp_path / "cached_out"),
                "mode": "restore_and_colorize",
                "target_resolution": "match_source",
                "thinking_level": "minimal",
                "reference_image_paths": [str(ref_anchor)],
            }
        ],
        client=_NeverCallClient(),
        cache_dir=cache_dir,
    )
    assert cached_res["status"] == "ok"
    assert cached_res["cache_hits"] == 1
    assert cached_res["submitted_requests"] == 0

    # Verify clean user cancellation via cancel_flag_file
    cancel_flag = tmp_path / "cancel.flag"
    cancel_client = _MockBatchFilesAndJobsClient(cancel_on_poll=cancel_flag)
    unprocessed_scan = _make_sample_jpg(tmp_path / "uncached_cancel.jpg", size=(640, 480), gray=80)
    cancel_res = restore_archival_photos_batch(
        [{"item_id": "c1", "source_path": str(unprocessed_scan), "output_dir": str(tmp_path / "cancel_out")}],
        client=cancel_client,
        cache_dir=cache_dir,
        cancel_flag_file=cancel_flag,
        poll_interval_s=0.01,
    )
    assert cancel_res["status"] == "canceled"
    assert cancel_res["canceled"] is True
    assert cancel_client.canceled_batches == ["batches/mock_job_456"]
