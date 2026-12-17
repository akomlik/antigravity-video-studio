"""Unit tests for the Spec-Hash-Bound Mandatory Pre-Render Guardrail (`PreRenderApprovalRequiredError`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agvs_core.timeline_builder import (
    PreRenderApprovalRequiredError,
    assert_human_pre_render_approval,
    compute_timeline_render_fingerprint,
    execute_edition_exports,
    record_human_pre_render_approval,
)


def test_pre_render_guardrail_blocks_unapproved_and_stale_revised_specs(tmp_path: Path) -> None:
    proj_dir = tmp_path / "2026-12-15_Test_Film"
    exp_dir = tmp_path / "exports"
    proj_dir.mkdir()
    exp_dir.mkdir()

    spec = {
        "project_name": "2026-12-15_Test_Film",
        "cuts": [{"cut_num": 1, "source": "clip1.mp4", "is_still": False, "src_in": 0.0, "dur": 5.0}],
    }
    scripts = {"ru": {"cue01": "Первая версия текста."}}
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (proj_dir / "narration_scripts.json").write_text(json.dumps(scripts), encoding="utf-8")

    # 1. Direct `execute_edition_exports` call WITHOUT human approval MUST hard-fail!
    with pytest.raises(PreRenderApprovalRequiredError, match="Mandatory Pre-Render Gate blocked"):
        execute_edition_exports(proj_dir=proj_dir, exports_dir=exp_dir)

    # 2. Recording approval for v1 unlocks `assert_human_pre_render_approval` for v1
    fp_v1 = compute_timeline_render_fingerprint(proj_dir)
    record_human_pre_render_approval(proj_dir, approved_by_quote="Nina loved it! Render")
    assert_human_pre_render_approval(proj_dir)

    # 3. EDGE CASE: Revising `timeline_spec.json` AFTER v1 approval MUST automatically invalidate v1's receipt!
    spec["cuts"][0]["dur"] = 6.5
    (proj_dir / "timeline_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    fp_v2 = compute_timeline_render_fingerprint(proj_dir)
    assert fp_v2 != fp_v1

    with pytest.raises(PreRenderApprovalRequiredError, match="Stale pre-render approval invalidated"):
        assert_human_pre_render_approval(proj_dir)
    with pytest.raises(PreRenderApprovalRequiredError, match="Stale pre-render approval invalidated"):
        execute_edition_exports(proj_dir=proj_dir, exports_dir=exp_dir)

    # 4. Re-approving v2 unlocks v2; revising `narration_scripts.json` invalidates it again!
    record_human_pre_render_approval(proj_dir, approved_by_quote="Looks great now, render v2")
    assert_human_pre_render_approval(proj_dir)

    scripts["ru"]["cue01"] = "Обновлённый текст после правок по сальса-бару."
    (proj_dir / "narration_scripts.json").write_text(json.dumps(scripts), encoding="utf-8")
    with pytest.raises(PreRenderApprovalRequiredError, match="Stale pre-render approval invalidated"):
        assert_human_pre_render_approval(proj_dir)

    # 5. `/swap-music` (`mux_audio_only=True`) and explicit `autonomous_overnight=True` pass cleanly
    assert_human_pre_render_approval(proj_dir, mux_audio_only=True)
    assert_human_pre_render_approval(proj_dir, autonomous_overnight=True)
