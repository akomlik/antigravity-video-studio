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
    assert all(eff not in ("push", "slide", "soft_wipe", "blur_dissolve", "light_sweep") for eff in tr_effects)
    assert tr_effects[-1] == "dip_to_black"
    # Cut 6 (Still) -> Cut 7 (Movie at src_in=0.0) must use EndAtCut so Movie B doesn't read negative pre-roll
    tr_6_to_7 = next(t for t in trs if t["to"] == v1["items"][6]["id"])
    assert tr_6_to_7["align"] == "EndAtCut"


def test_unedited_movie_still_horizon_leveling_16x9_crop_and_pre_edited_bypass(tmp_path: Path) -> None:
    import math
    from PIL import Image, ImageDraw
    from agvs_core.still_choreography import (
        detect_still_horizon_tilt_deg,
        ensure_polished_movie_still,
        is_still_already_user_edited,
    )

    ov_dir = tmp_path / "overlays"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True)

    # 1. Build a crooked 4:3 BleeqUP Rover / unedited snapshot with a +6.0 deg clockwise horizon tilt
    w, h = 1600, 1200
    im_tilted = Image.new("RGB", (w, h), (196, 218, 242))  # sky
    draw = ImageDraw.Draw(im_tilted)
    slope = math.tan(math.radians(6.0))
    cy = h * 0.50
    y_left = cy - (w * 0.5) * slope
    y_right = cy + (w * 0.5) * slope
    draw.polygon([(0, y_left), (w, y_right), (w, h), (0, h)], fill=(78, 66, 54))  # desert mountain ridge

    crooked_path = raw_dir / "IMG_1796928500000.JPG"
    im_tilted.save(crooked_path, "JPEG", quality=95)

    measured_tilt = detect_still_horizon_tilt_deg(im_tilted)
    assert 5.3 <= measured_tilt <= 6.7

    polished_p = ensure_polished_movie_still(crooked_path, ov_dir, raw_dir=raw_dir, crop_to_16x9=True, enable_vision=False)
    assert polished_p != crooked_path
    assert polished_p.name == "polished_IMG_1796928500000.jpg"

    with Image.open(polished_p) as out_im:
        ow, oh = out_im.size
        # Framed to 16:9 with zero black corner triangles and level horizon (< 0.6 deg residual)
        assert abs((ow / float(oh)) - (16.0 / 9.0)) <= 0.02
        residual_tilt = detect_still_horizon_tilt_deg(out_im)
        assert abs(residual_tilt) <= 0.6
        for cx, cy_pt in ((2, 2), (ow - 3, 2), (2, oh - 3), (ow - 3, oh - 3)):
            r, g, b = out_im.getpixel((cx, cy_pt))
            assert (r + g + b) > 40, f"Unexpected black rotation corner at {(cx, cy_pt)}"

    # 2. Pre-edited 16:9 iPhone crop OR `.AAE` Apple Photos sidecar is bypassed untouched!
    pre_16x9 = raw_dir / "IMG_9816.JPG"
    Image.new("RGB", (1920, 1080), (120, 140, 160)).save(pre_16x9, "JPEG")
    assert is_still_already_user_edited(pre_16x9, raw_dir=raw_dir) is True
    assert ensure_polished_movie_still(pre_16x9, ov_dir, raw_dir=raw_dir) == pre_16x9

    iphone_4x3_with_aae = raw_dir / "IMG_9846.JPG"
    Image.new("RGB", (1600, 1200), (120, 140, 160)).save(iphone_4x3_with_aae, "JPEG")
    (raw_dir / "IMG_9846.AAE").write_text("<plist/>", encoding="utf-8")
    assert is_still_already_user_edited(iphone_4x3_with_aae, raw_dir=raw_dir) is True
    assert ensure_polished_movie_still(iphone_4x3_with_aae, ov_dir, raw_dir=raw_dir) == iphone_4x3_with_aae


def test_plumb_vertical_walls_and_iphone_gyro_level_prevent_perspective_roof_tilt(tmp_path: Path) -> None:
    """Regression test (IMG_0088): never rotate a level building photo onto its 2-point perspective roofline!"""
    import math
    from PIL import Image, ImageDraw
    from agvs_core.still_choreography import (
        detect_still_horizon_tilt_deg,
        ensure_polished_movie_still,
        is_iphone_camera_still,
    )

    w, h = 1600, 1200
    im_bldg = Image.new("RGB", (w, h), (135, 190, 245))  # sky
    d = ImageDraw.Draw(im_bldg)
    # 2-point perspective roofline sloping -8.5 deg downward toward the left vanishing point
    slope = math.tan(math.radians(-8.5))
    y_l = 420 - (w * 0.5) * slope
    y_r = 420 + (w * 0.5) * slope
    d.polygon([(120, y_l), (1480, y_r), (1480, 1050), (120, 1050)], fill=(195, 110, 85))
    # Plumb vertical walls, doorway, windows, and signposts (90 deg under gravity!)
    for vx in (120, 460, 580, 760, 880, 1120, 1320, 1480):
        d.line([(vx, 340), (vx, 1050)], fill=(35, 30, 28), width=7)

    # Even without iPhone EXIF, plumb vertical walls prove 0.0 deg camera tilt!
    assert detect_still_horizon_tilt_deg(im_bldg) == 0.0

    # And with a sibling .HEIC master (iPhone gyro-leveled still), auto-rotation is unconditionally 0.0 deg
    raw_dir = tmp_path / "raw_iph"
    ov_dir = tmp_path / "ov_iph"
    raw_dir.mkdir()
    jpg_p = raw_dir / "IMG_0088.jpg"
    im_bldg.save(jpg_p, "JPEG", quality=95)
    (raw_dir / "IMG_0088.HEIC").write_bytes(b"heic")
    assert is_iphone_camera_still(jpg_p, raw_dir=raw_dir) is True
    out_p = ensure_polished_movie_still(jpg_p, ov_dir, raw_dir=raw_dir, crop_to_16x9=True, enable_vision=False)
    meta = (ov_dir / ".polished_IMG_0088.json").read_text(encoding="utf-8")
    assert '"horizon_level_deg": 0.0' in meta
    assert out_p.exists()

    # Verify `detect_vertical_plumb_lean_deg` catches a -8.4 deg "Tower of Pisa" rotated architectural image
    from agvs_core.still_choreography import _rotate_and_crop_inscribed, detect_vertical_plumb_lean_deg

    assert abs(detect_vertical_plumb_lean_deg(im_bldg)) < 1.0
    pisa_im = _rotate_and_crop_inscribed(im_bldg, -8.4)
    pisa_lean = detect_vertical_plumb_lean_deg(pisa_im)
    assert abs(pisa_lean) >= 6.5, f"Expected strong 'Tower of Pisa' lean detection, got {pisa_lean}"


def test_vertical_3x4_portrait_close_face_never_clips_chin_or_forehead() -> None:
    """Regression test (IMG_1218 Saratoga Mimi's 3:4 portrait): full face + chin must stay inside 16:9 across all 5 keyframes."""
    det = {
        "faces": [{"x": 0.44085, "y": 0.51690, "w": 0.25691, "h": 0.19189, "area": 0.04930}],
        "humans": [{"x": 0.50195, "y": 0.66083, "w": 0.98828, "h": 0.68708, "area": 0.67903}],
        "objects": [
            {"x": 0.52055, "y": 0.67468, "w": 0.95889, "h": 0.64185, "area": 0.61546},
            {"x": 0.34131, "y": 0.19424, "w": 0.36133, "h": 0.14911, "area": 0.05388},
        ],
        "attention": [{"x": 0.50232, "y": 0.48804, "w": 0.42603, "h": 0.42725, "area": 0.18202}],
        "signs": [],
    }
    src_w, src_h = 1936, 2592
    anchors = extract_story_anchors(det, src_w, src_h)
    assert anchors["kind"] == "single_person_close"

    eff, _ = build_ken_burns_keyframes("pull_out_from_subject", anchors, duration_s=5.3, src_w=src_w, src_h=src_h)
    pos_kfs = eff["params"]["position"]["keyframes"]
    scl_kfs = eff["params"]["scale"]["keyframes"]
    fy, fh = 0.51690, 0.19189

    for idx, (pkf, skf) in enumerate(zip(pos_kfs, scl_kfs)):
        pv = pkf["value"]["Vec2"]
        sv = float(skf["value"]["Float"])
        _assert_zero_black_borders(sv, pv["x"], pv["y"], src_w, src_h)
        k = sv / 100.0
        forehead_y = pv["y"] + k * ((fy - fh * 0.52) - 0.5) * src_h
        chin_y = pv["y"] + k * ((fy + fh * 0.62) - 0.5) * src_h
        assert forehead_y >= 80.0, f"Keyframe {idx} clipped forehead: y={forehead_y:.1f}"
        assert chin_y <= 1980.0, f"Keyframe {idx} clipped chin: y={chin_y:.1f} (was 2576px before fix!)"


def test_director_pull_out_from_flower_garden_to_wide_building() -> None:
    """Regression test (IMG_0088): narrow zoom_start=1.85 on flower garden [0.54, 0.75] pulls out to full wide 1.006x building."""
    src_w, src_h = 5712, 3213
    anchors = {
        "kind": "scenic_vista",
        "primary": (0.54, 0.75),
        "secondary": (0.50, 0.50),
        "face_top_v": None,
        "face_bottom_v": None,
        "group_span_w": 0.0,
        "zoom_start": 1.85,
        "zoom_end": 1.006,
        "target_screen_xy": (0.50, 0.56),
    }
    eff, _ = build_ken_burns_keyframes("pull_out_from_subject", anchors, duration_s=5.5, src_w=src_w, src_h=src_h)
    scl_kfs = eff["params"]["scale"]["keyframes"]
    pos_kfs = eff["params"]["position"]["keyframes"]
    s0 = float(scl_kfs[0]["value"]["Float"])
    s1 = float(scl_kfs[-1]["value"]["Float"])
    assert s0 > s1 * 1.75, f"Expected >=1.75x zoom pull-out, got s0={s0} -> s1={s1}"
    for pkf, skf in zip(pos_kfs, scl_kfs):
        pv = pkf["value"]["Vec2"]
        _assert_zero_black_borders(float(skf["value"]["Float"]), pv["x"], pv["y"], src_w, src_h)


def test_wide_edge_couple_selfie_never_clips_outer_left_or_right_face() -> None:
    """Regression test (IMG_0110 Mi Casa selfie): wide outer faces at x=0.157 and x=0.883 must both stay inside [15..3825]."""
    det = {
        "faces": [
            {"x": 0.15656, "y": 0.35657, "w": 0.17691, "h": 0.31451, "area": 0.05564},
            {"x": 0.88292, "y": 0.37443, "w": 0.14453, "h": 0.25695, "area": 0.03714},
        ],
        "humans": [],
        "objects": [],
        "attention": [{"x": 0.50, "y": 0.45, "w": 0.80, "h": 0.70, "area": 0.56}],
        "signs": [],
    }
    src_w, src_h = 3792, 2133
    anchors = extract_story_anchors(det, src_w, src_h)
    for style in ("push_in_to_subject", "pull_out_from_subject", "pan_left_to_right"):
        eff, _ = build_ken_burns_keyframes(style, anchors, duration_s=4.5, src_w=src_w, src_h=src_h)
        for pkf, skf in zip(eff["params"]["position"]["keyframes"], eff["params"]["scale"]["keyframes"]):
            pv = pkf["value"]["Vec2"]
            sv = float(skf["value"]["Float"])
            _assert_zero_black_borders(sv, pv["x"], pv["y"], src_w, src_h)
            k = sv / 100.0
            left_x = pv["x"] + k * ((0.15656 - 0.17691 * 0.46) - 0.5) * src_w
            right_x = pv["x"] + k * ((0.88292 + 0.14453 * 0.46) - 0.5) * src_w
            assert left_x >= 15.0, f"{style} clipped left face: {left_x:.1f}"
            assert right_x <= 3825.0, f"{style} clipped right face: {right_x:.1f}"





