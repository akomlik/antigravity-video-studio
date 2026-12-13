"""Unit tests for Apple Vision subject-aware Ken Burns choreography and varied V1 GPU transitions."""

from __future__ import annotations

from pathlib import Path

from agvs_core.still_choreography import (
    KEN_BURNS_STYLES,
    build_ken_burns_keyframes,
    choose_ken_burns_style,
    extract_story_anchors,
    plan_v1_transitions,
    solve_viewport_for_focus,
)
from agvs_core.timeline_builder import build_fcproj_document


def _assert_zero_black_borders(scale_pct: float, pos_x: float, pos_y: float, src_w: int, src_h: int, seq_w: int = 3840, seq_h: int = 2160) -> None:
    k = scale_pct / 100.0
    wr = src_w * k
    hr = src_h * k
    assert wr >= seq_w - 0.5, f"Rendered width {wr} < {seq_w}"
    assert hr >= seq_h - 0.5, f"Rendered height {hr} < {seq_h}"
    assert pos_x - wr / 2.0 <= 0.5, f"Left black bar: {pos_x - wr / 2.0}"
    assert pos_x + wr / 2.0 >= seq_w - 0.5, f"Right black bar: {pos_x + wr / 2.0}"
    assert pos_y - hr / 2.0 <= 0.5, f"Top black bar: {pos_y - hr / 2.0}"
    assert pos_y + hr / 2.0 >= seq_h - 0.5, f"Bottom black bar: {pos_y + hr / 2.0}"


def test_bike_to_face_tilt_up_reveal_and_zero_black_borders():
    """Verify a 4:3 / 16:10 rider+bike selfie tilts up from lower bike to upper face with zero vertical cutouts."""
    det = {
        "faces": [{"x": 0.32, "y": 0.13, "w": 0.05, "h": 0.07, "area": 0.0035}],
        "humans": [{"x": 0.32, "y": 0.49, "w": 0.25, "h": 0.91, "area": 0.2275}],
        "objects": [{"x": 0.48, "y": 0.55, "w": 0.49, "h": 0.85, "area": 0.4165}],
        "attention": [{"x": 0.41, "y": 0.41, "w": 0.55, "h": 0.82, "area": 0.4510}],
        "signs": [],
    }
    src_w, src_h = 5707, 3616
    anchors = extract_story_anchors(det, src_w, src_h)
    assert anchors["kind"] == "single_person_full"
    style = choose_ken_burns_style(anchors, src_w, src_h, recent_styles=[], cut_index=0)
    assert style == "tilt_up_reveal"

    eff, _ = build_ken_burns_keyframes(style, anchors, duration_s=5.5, src_w=src_w, src_h=src_h)
    pos_kfs = eff["params"]["position"]["keyframes"]
    scl_kfs = eff["params"]["scale"]["keyframes"]
    assert len(pos_kfs) == 5
    p0 = pos_kfs[0]["value"]["Vec2"]
    p1 = pos_kfs[-1]["value"]["Vec2"]
    s1 = scl_kfs[-1]["value"]["Float"]

    # Starts lower on bike (smaller pos_y) and tilts UP to face + sky above helmet (larger pos_y)
    assert p1["y"] - p0["y"] >= 500.0
    # Mandatory Post-Reveal Landing Hold: arrives at final (p1, s1) at least 1.5s BEFORE cut end (source_in=1.0 + 5.5 = 6.5s)
    t_arrive_s = pos_kfs[3]["time"] / 254016000000
    assert t_arrive_s <= 1.0 + 5.5 - 1.50
    assert pos_kfs[3]["value"]["Vec2"] == p1
    # Top of photo (sy = 0) must be flush at Y = 0 (pos_y == H_r / 2) with zoomed waist-up scale so full sky above helmet shows!
    hr_end = src_h * (s1 / 100.0)
    assert abs(p1["y"] - hr_end / 2.0) <= 1.0
    assert s1 >= 90.0

    for pkf, skf in zip(pos_kfs, scl_kfs):
        pv = pkf["value"]["Vec2"]
        _assert_zero_black_borders(skf["value"]["Float"], pv["x"], pv["y"], src_w, src_h)


def test_anti_repetition_across_consecutive_stills():
    """Verify consecutive stills never repeat the same Ken Burns archetype and never expose black edges."""
    recent: list[str] = []
    dims = [(4656, 3496), (4032, 3024), (3840, 2400), (4028, 2266), (3024, 4032)]
    for i in range(14):
        w, h = dims[i % len(dims)]
        anc = {"kind": "scenic_vista", "primary": (0.45, 0.42), "secondary": (0.64, 0.60)}
        st = choose_ken_burns_style(anc, w, h, recent, cut_index=i)
        if recent:
            assert st != recent[-1], f"Repeated Ken Burns style {st} at index {i}"
        recent.append(st)
        eff, _ = build_ken_burns_keyframes(st, anc, duration_s=3.5, src_w=w, src_h=h)
        for pkf, skf in zip(eff["params"]["position"]["keyframes"], eff["params"]["scale"]["keyframes"]):
            pk = pkf["value"]["Vec2"]
            sk = skf["value"]["Float"]
            _assert_zero_black_borders(sk, pk["x"], pk["y"], w, h)
    assert len(set(recent)) >= 4


def test_varied_v1_transitions_and_handle_safe_alignment(tmp_path: Path):
    """Verify build_fcproj_document emits varied V1 GPU transitions and upgrades legacy blur_pillarbox stills."""
    raw_dir = tmp_path / "raw"
    overlays_dir = tmp_path / "overlays"
    proj_dir = tmp_path / "proj"
    raw_dir.mkdir()
    overlays_dir.mkdir()
    proj_dir.mkdir()

    for name in ("bookend_intro_4K.mp4", "bookend_outro_4K.mp4"):
        (overlays_dir / name).write_bytes(b"\x00" * 512)
    for name in ("v1.mp4", "s1.jpg", "s2.jpg", "P1140856.jpg", "IMG_9797.jpg", "v2.mp4", "bgm.mp3"):
        (raw_dir / name).write_bytes(b"\x00" * 512)

    cuts = [
        {"cut_num": 1, "source": "bookend_intro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 3.5},
        {"cut_num": 2, "source": "v1.mp4", "is_still": False, "src_in": 0.0, "dur": 5.0},
        {"cut_num": 3, "source": "s1.jpg", "is_still": True, "dur": 3.5, "desc": "Bridge mosaic"},
        {"cut_num": 4, "source": "s2.jpg", "is_still": True, "dur": 3.5, "desc": "Garden sign"},
        {"cut_num": 5, "source": "P1140856.jpg", "is_still": True, "dur": 4.5, "desc": "Feb 2021 Flashback at sign"},
        {"cut_num": 6, "source": "IMG_9797.jpg", "is_still": True, "dur": 4.5, "framing": "blur_pillarbox", "desc": "2026 Match-Cut at same sign"},
        {"cut_num": 7, "source": "v2.mp4", "is_still": False, "src_in": 0.0, "dur": 5.0},
        {"cut_num": 8, "source": "bookend_outro_4K.mp4", "is_still": False, "src_in": 0.0, "dur": 4.5},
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
        dimension_lookup=lambda _p, is_st: (4032, 3024) if is_st else (3840, 2160),
        duration_lookup=lambda _p: 20.0,
    )
    seq = doc["project"]["items"][str(doc["view"]["active_sequence"])]["kind"]["Sequence"]
    v1 = seq["video_tracks"][0]
    # Legacy blur_pillarbox on IMG_9797.jpg upgraded to full-bleed raw IMG_9797.jpg
    assert all("pillarbox_" not in it["name"] for it in v1["items"])
    trs = v1["transitions"]
    tr_effects = [t["effect"]["effect"] for t in trs]
    assert len(trs) >= 6
    assert "light_leak" in tr_effects
    assert "film_dissolve" in tr_effects
    assert all(eff not in ("push", "slide", "soft_wipe", "blur_dissolve") for eff in tr_effects)
    assert tr_effects[-1] == "dip_to_black"
    # Cut 6 (Still) -> Cut 7 (Movie at src_in=0.0) must use EndAtCut so Movie B doesn't read negative pre-roll
    tr_6_to_7 = next(t for t in trs if t["to"] == v1["items"][6]["id"])
    assert tr_6_to_7["align"] == "EndAtCut"
