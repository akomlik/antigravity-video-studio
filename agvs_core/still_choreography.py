"""Subject-aware Ken Burns choreography (Apple Neural Engine Vision) and varied GPU video transitions for FilmCraft v17."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from agvs_core.config import get_cache_dir

TICKS_PER_SEC = 254016000000
STILL_PREROLL_S = 1.2
STILL_HANDLE_PAD_S = 0.62

KEN_BURNS_STYLES: tuple[str, ...] = (
    "tilt_up_reveal",
    "pull_out_from_subject",
    "push_in_to_subject",
    "pan_left_to_right",
    "pan_right_to_left",
    "tilt_down_discover",
    "diagonal_reveal_in",
)

_SWIFT_VISION_SRC = r"""
import Foundation
import Vision

struct BBox: Codable {
    let x: Double
    let y: Double
    let w: Double
    let h: Double
    let area: Double
    let label: String?
}

struct ImageResult: Codable {
    let faces: [BBox]
    let humans: [BBox]
    let objects: [BBox]
    let attention: [BBox]
    let signs: [BBox]
}

func toTopLeft(_ r: CGRect, label: String? = nil) -> BBox {
    let x = Double(r.midX)
    let y = Double(1.0 - r.midY)
    let w = Double(r.width)
    let h = Double(r.height)
    return BBox(x: x, y: y, w: w, h: h, area: w * h, label: label)
}

var output: [String: ImageResult] = [:]
let args = Array(CommandLine.arguments.dropFirst())

for path in args {
    let url = URL(fileURLWithPath: path)
    let handler = VNImageRequestHandler(url: url, options: [:])
    let faceReq = VNDetectFaceRectanglesRequest()
    let humanReq = VNDetectHumanRectanglesRequest()
    humanReq.upperBodyOnly = false
    let attnReq = VNGenerateAttentionBasedSaliencyImageRequest()
    let objReq = VNGenerateObjectnessBasedSaliencyImageRequest()
    let txtReq = VNRecognizeTextRequest()
    txtReq.recognitionLevel = .fast
    txtReq.usesLanguageCorrection = false

    do {
        try handler.perform([faceReq, humanReq, attnReq, objReq, txtReq])
    } catch {
        output[path] = ImageResult(faces: [], humans: [], objects: [], attention: [], signs: [])
        continue
    }

    let faces = (faceReq.results ?? [])
        .map { toTopLeft($0.boundingBox) }
        .sorted { $0.area > $1.area }
    let humans = (humanReq.results ?? [])
        .map { toTopLeft($0.boundingBox) }
        .sorted { $0.area > $1.area }
    let attn = (attnReq.results?.first?.salientObjects ?? [])
        .map { toTopLeft($0.boundingBox) }
        .sorted { $0.area > $1.area }
    let objs = Array((objReq.results?.first?.salientObjects ?? [])
        .map { toTopLeft($0.boundingBox) }
        .sorted { $0.area > $1.area }
        .prefix(4))

    var signs: [BBox] = []
    for obs in (txtReq.results ?? []) {
        guard let cand = obs.topCandidates(1).first, cand.confidence >= 0.55 else { continue }
        let s = cand.string.trimmingCharacters(in: .whitespacesAndNewlines)
        let nonSpace = s.unicodeScalars.filter { !CharacterSet.whitespaces.contains($0) }
        let alphaCount = nonSpace.filter { CharacterSet.alphanumerics.contains($0) }.count
        let ratio = nonSpace.isEmpty ? 0.0 : Double(alphaCount) / Double(nonSpace.count)
        if alphaCount >= 4 && ratio >= 0.78 && obs.boundingBox.height >= 0.018 {
            signs.append(toTopLeft(obs.boundingBox, label: s))
        }
    }
    signs.sort { $0.area > $1.area }

    output[path] = ImageResult(
        faces: faces,
        humans: humans,
        objects: objs,
        attention: attn,
        signs: Array(signs.prefix(4))
    )
}

let enc = JSONEncoder()
if let data = try? enc.encode(output), let str = String(data: data, encoding: .utf8) {
    print(str)
} else {
    print("{}")
}
"""


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def is_static_chart_or_card(name: str, src_w: int, src_h: int, seq_w: int = 3840, seq_h: int = 2160) -> bool:
    low = name.lower()
    if any(tok in low for tok in ("-4k.", "graphic", "card", "xert-", "windsock", "screenshot")):
        return True
    if src_w == seq_w and src_h == seq_h and "strava" in low:
        return True
    return False


def is_still_already_user_edited(
    img_path: Path,
    *,
    raw_dir: Path | None = None,
    w: int | None = None,
    h: int | None = None,
) -> bool:
    """
    Detect whether Alexander already pre-edited/cropped a still on iPhone Photos or Lightroom Classic
    so AGVS preserves manual horizon/16:9/tone edits untouched instead of double-adjusting them.
    """
    name = img_path.name
    low = name.lower()
    stem = img_path.stem
    if low.startswith(("polished_", "pillarbox_")):
        return True
    parts_low = {p.lower() for p in img_path.parts}
    if any(k in parts_low for k in ("lr_published_4k", "lr_curated", "lr_exports", "archival_pulls")):
        return True
    # iOS Photos edited export naming (`IMG_E1234.JPG`) or explicit `-Edit` suffix
    if low.startswith("img_e") and len(stem) >= 6 and stem[5:].isdigit():
        return True
    if stem.lower().endswith("-edit"):
        return True

    # Companion Apple Photos non-destructive edit sidecar (`<stem>.AAE`) in same folder or `raw_dir`
    search_dirs = [img_path.parent]
    if raw_dir is not None and raw_dir not in search_dirs:
        search_dirs.append(raw_dir)
    for d in search_dirs:
        if (d / f"{stem}.AAE").exists() or (d / f"{stem}.aae").exists():
            return True

    try:
        with Image.open(img_path) as im:
            exif = im.getexif()
            software = str(exif.get(305) or "").lower()
            if "lightroom" in software or "photoshop" in software:
                return True
            if w is None or h is None:
                im_t = ImageOps.exif_transpose(im)
                w, h = im_t.size
    except Exception:
        pass

    if w and h:
        if is_static_chart_or_card(name, w, h):
            return True
        # Raw iPhone (.HEIC), BleeqUP Rover, and Lumix/DSLR sensors shoot 4:3 or 3:2;
        # arriving at landscape 16:9 proves manual 16:9 crop was already performed!
        if w > h and abs((float(w) / float(h)) - (16.0 / 9.0)) <= 0.025:
            return True
    return False


def is_iphone_camera_still(img_path: Path, *, raw_dir: Path | None = None) -> bool:
    """
    Detect whether a still originated from an Apple iPhone/iPad camera (via EXIF Make/Model, `.HEIC` format,
    or a same-stem `.HEIC` master in `img_path.parent` / `raw_dir`).
    Alexander shoots iPhone stills with the built-in gyro level enabled, so naive 2D edge leveling must NEVER
    rotate them onto receding 2-point perspective rooflines or railings!
    """
    ext_low = img_path.suffix.lower()
    if ext_low in (".heic", ".heif"):
        return True
    stem = img_path.stem
    search_dirs = [img_path.parent]
    if raw_dir is not None and raw_dir not in search_dirs:
        search_dirs.append(raw_dir)
    for d in search_dirs:
        if (d / f"{stem}.HEIC").exists() or (d / f"{stem}.heic").exists():
            return True
    try:
        with Image.open(img_path) as im:
            exif = im.getexif()
            make = str(exif.get(271) or "").lower()
            model = str(exif.get(272) or "").lower()
            if "apple" in make or "iphone" in model or "ipad" in model:
                return True
    except Exception:
        pass
    return False


def _peak_from_angle_histogram(hist: list[float], max_abs_deg: float, step_deg: float, min_snr: float = 2.15) -> tuple[float, float]:
    """Return `(est_deg, peak_to_mean_ratio)` from a `[-max_abs_deg, +max_abs_deg]` angle energy histogram."""
    n_bins = len(hist)
    if n_bins == 0:
        return 0.0, 0.0
    smoothed = [0.0] * n_bins
    for i in range(n_bins):
        acc = 0.0
        wsum = 0.0
        for d, kw in ((-2, 1.0), (-1, 2.0), (0, 3.0), (1, 2.0), (2, 1.0)):
            j = i + d
            if 0 <= j < n_bins:
                acc += hist[j] * kw
                wsum += kw
        smoothed[i] = acc / max(1.0, wsum)

    best_idx = max(range(n_bins), key=lambda i: smoothed[i])
    peak_val = smoothed[best_idx]
    mean_val = sum(smoothed) / float(n_bins)
    if mean_val <= 1e-6:
        return 0.0, 0.0
    ratio = peak_val / mean_val
    if ratio < min_snr:
        return 0.0, ratio

    fine_idx = float(best_idx)
    if 0 < best_idx < n_bins - 1:
        y_l, y_c, y_r = smoothed[best_idx - 1], smoothed[best_idx], smoothed[best_idx + 1]
        denom = (y_l - 2.0 * y_c + y_r)
        if abs(denom) > 1e-6:
            fine_idx += 0.5 * (y_l - y_r) / denom
    est_deg = -max_abs_deg + fine_idx * step_deg
    return est_deg, ratio


def detect_still_horizon_tilt_deg(img_rgb: Image.Image, *, max_abs_deg: float = 14.0) -> float:
    """
    Estimate clockwise head-tilt / horizon-roll angle in degrees (`[-max_abs_deg, +max_abs_deg]`).
    Positive return `+theta` means the horizon drops downward to the right (`dy/dx > 0`), so calling
    `img.rotate(+theta)` (Pillow counter-clockwise) levels the horizon to `0.0°`.

    Vertical Plumb-Line Gravity Guard:
      Architectural rooflines, railings, curbs, and window blinds recede at `3°–25°` 2-point perspective
      angles toward vanishing points even when the camera is 100% dead-level, whereas vertical walls,
      doorframes, window mullions, and poles remain plumb (`90°`) under gravity. Whenever strong near-vertical
      structural edges exist:
        - If vertical lines are already plumb (`|vert_deg| < 1.35°`), return `0.0°` (never rotate onto a perspective roof!).
        - Otherwise require horizontal and vertical axes to agree on the exact same camera roll (`|horiz_deg - vert_deg| <= 1.6°`).
    """
    w0, h0 = img_rgb.size
    if w0 < 48 or h0 < 48:
        return 0.0

    target_w = 320
    target_h = max(48, int(round(target_w * (float(h0) / float(w0)))))
    gray = img_rgb.convert("L").resize((target_w, target_h), Image.Resampling.LANCZOS)  # anti-aliased: BILINEAR from 4K+ aliased and gave resolution-dependent (0.0 vs -10.8 deg) tilt estimates
    gray = gray.filter(ImageFilter.GaussianBlur(radius=1.0))
    px = gray.load()

    step_deg = 0.20
    n_bins = int(round((2.0 * max_abs_deg) / step_deg)) + 1
    hist_h = [0.0] * n_bins
    hist_v = [0.0] * n_bins
    total_near_horiz_energy = 0.0
    total_near_vert_energy = 0.0

    y_lo = max(2, int(round(target_h * 0.08)))
    y_hi = min(target_h - 2, int(round(target_h * 0.85)))
    x_lo = max(2, int(round(target_w * 0.05)))
    x_hi = min(target_w - 2, int(round(target_w * 0.95)))

    for y in range(y_lo, y_hi):
        for x in range(x_lo, x_hi):
            gx = (
                (px[x + 1, y - 1] + 2 * px[x + 1, y] + px[x + 1, y + 1])
                - (px[x - 1, y - 1] + 2 * px[x - 1, y] + px[x - 1, y + 1])
            )
            gy = (
                (px[x - 1, y + 1] + 2 * px[x, y + 1] + px[x + 1, y + 1])
                - (px[x - 1, y - 1] + 2 * px[x, y - 1] + px[x + 1, y - 1])
            )
            mag = math.hypot(gx, gy)
            if mag < 42.0:
                continue
            w_val = mag * mag

            # 1. Near-horizontal edge tangent `(tx, ty)` with `tx >= 0`
            tx, ty = -float(gy), float(gx)
            if tx < 0.0:
                tx, ty = -tx, -ty
            ang_h = math.degrees(math.atan2(ty, tx))
            if abs(ang_h) <= max_abs_deg:
                b_h = int(round((ang_h + max_abs_deg) / step_deg))
                if 0 <= b_h < n_bins:
                    hist_h[b_h] += w_val
                    total_near_horiz_energy += w_val

            # 2. Near-vertical plumb-line tangent `(vx, vy)` pointing downward (`vy >= 0`):
            # When camera rolls clockwise (`+theta` horizon drop to right), plumb lines lean `-vx` (`atan2(-vx, vy) == +theta`).
            vx, vy = -float(gy), float(gx)
            if vy < 0.0:
                vx, vy = -vx, -vy
            ang_v = math.degrees(math.atan2(-vx, vy))
            if abs(ang_v) <= max_abs_deg:
                b_v = int(round((ang_v + max_abs_deg) / step_deg))
                if 0 <= b_v < n_bins:
                    hist_v[b_v] += w_val
                    total_near_vert_energy += w_val

    if total_near_horiz_energy <= 1e-3:
        return 0.0

    est_h, ratio_h = _peak_from_angle_histogram(hist_h, max_abs_deg, step_deg, min_snr=2.15)
    if abs(est_h) < 0.55:
        return 0.0

    # Check vertical plumb-line constraint whenever architectural / vertical structures exist in frame
    if total_near_vert_energy >= 0.16 * total_near_horiz_energy:
        est_v, ratio_v = _peak_from_angle_histogram(hist_v, max_abs_deg, step_deg, min_snr=1.80)
        if ratio_v >= 1.80:
            # Plumb verticals prove camera is already level (`est_h` is a 2-point perspective roofline/railing!)
            if abs(est_v) < 1.35:
                return 0.0
            # Require horizontal and vertical tilt estimates to agree on true rigid-body camera roll
            if abs(est_h - est_v) > 1.60:
                return 0.0
            return round(est_v, 2)

    return round(est_h, 2)


_VIDEO_STATIC_ROLL_MEM_CACHE: dict[str, float] = {}


def detect_video_static_horizon_roll_deg(
    video_path: Path | str,
    *,
    start_s: float = 0.0,
    dur_s: float = 10.0,
    min_abs_deg: float = 1.75,
    max_abs_deg: float = 6.5,
    cache_dir: Path | None = None,
) -> float:
    """
    Auto-detect persistent static camera mount/strap roll (such as `-2.5°` to `-3.2°` on a rear-facing
    under-saddle DJI Osmo Flexible Mount) by sampling 3 frames across `[start_s, start_s + dur_s]`.

    Returns the FilmCraft / FFmpeg clockwise `rotation_deg` needed to level the frame (e.g. `-2.8` when
    the horizon drops downward to the right by `+2.8°`), or `0.0` when the frame is already level or
    exhibits transient cornering lean rather than consistent static mount roll.

    Caches per `(resolved_path, mtime_ns, 120s_bucket)` so multi-clip timelines probe once per 2-minute
    corridor while still adapting when a camera is swapped mid-clip from rear flex-mount to front mount.
    """
    vp = Path(video_path)
    if not vp.exists():
        return 0.0
    try:
        st = vp.stat()
    except OSError:
        return 0.0

    bucket = int(max(0.0, float(start_s)) // 120.0)
    cache_key = f"{vp.resolve()}:{st.st_mtime_ns}:b{bucket}"
    if cache_key in _VIDEO_STATIC_ROLL_MEM_CACHE:
        return _VIDEO_STATIC_ROLL_MEM_CACHE[cache_key]

    disk_cache_path = (Path(cache_dir) if cache_dir else get_cache_dir()) / ".video_static_roll_cache.json"
    disk_map: dict[str, float] = {}
    if disk_cache_path.exists():
        try:
            loaded = json.loads(disk_cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                disk_map = {str(k): float(v) for k, v in loaded.items() if isinstance(v, (int, float))}
                if cache_key in disk_map:
                    val = float(disk_map[cache_key])
                    _VIDEO_STATIC_ROLL_MEM_CACHE[cache_key] = val
                    return val
        except Exception:
            disk_map = {}

    eff_dur = max(1.0, float(dur_s))
    sample_ts = [
        round(max(0.0, float(start_s) + frac * eff_dur), 2)
        for frac in (0.18, 0.50, 0.82)
    ]
    estimates: list[float] = []
    import io

    for ts in sample_ts:
        try:
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{ts:.2f}",
                    "-i",
                    str(vp),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=1280:-1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "-",
                ],
                capture_output=True,
                check=False,
                timeout=8,
            )
            if res.returncode == 0 and len(res.stdout) > 512:
                with Image.open(io.BytesIO(res.stdout)) as fim:
                    rgb_f = fim.convert("RGB")
                    # Use gravity-anchored vertical plumb lines (poles, wind-turbine masts, walls) at 720p
                    # rather than road-trapezoid / mountain-slope horizontals so level clips never false-tilt!
                    plumb_cw = detect_vertical_plumb_lean_deg(rgb_f, max_abs_deg=max_abs_deg)
                if abs(plumb_cw) >= 1.2:
                    estimates.append(float(plumb_cw))
        except Exception:
            continue

    result_rot_deg = 0.0
    if len(estimates) == 3:
        signs_pos = sum(1 for e in estimates if e > 0)
        signs_neg = sum(1 for e in estimates if e < 0)
        if signs_pos == 3 or signs_neg == 3:
            spread = max(estimates) - min(estimates)
            med = sorted(estimates)[1]
            if spread <= 0.95 and min_abs_deg <= abs(med) <= max_abs_deg:
                # `med > 0` means plumb lines lean clockwise (+CW), requiring `-med` CCW FilmCraft/FFmpeg rotation.
                result_rot_deg = round(-med, 2)

    _VIDEO_STATIC_ROLL_MEM_CACHE[cache_key] = result_rot_deg
    try:
        disk_cache_path.parent.mkdir(parents=True, exist_ok=True)
        disk_map[cache_key] = result_rot_deg
        disk_cache_path.write_text(json.dumps(disk_map, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    return result_rot_deg


def detect_vertical_plumb_lean_deg(img_rgb: Image.Image, *, max_abs_deg: float = 14.0) -> float:
    """
    Measure architectural vertical plumb-line lean in degrees (`[-max_abs_deg, +max_abs_deg]`).
    Returns `0.0` when the frame lacks strong vertical structural edges (e.g. open nature / portrait close-ups),
    and returns the dominant vertical lean angle (e.g. `~8.4°` on a 'Tower of Pisa' mis-leveled building still)
    when architectural walls, doorways, window mullions, or poles lean consistently off-plumb (`90°`).
    """
    w0, h0 = img_rgb.size
    if w0 < 48 or h0 < 48:
        return 0.0

    target_w = 320
    target_h = max(48, int(round(target_w * (float(h0) / float(w0)))))
    gray = img_rgb.convert("L").resize((target_w, target_h), Image.Resampling.LANCZOS)  # anti-aliased: BILINEAR from 4K+ aliased and gave resolution-dependent (0.0 vs -10.8 deg) tilt estimates
    gray = gray.filter(ImageFilter.GaussianBlur(radius=1.0))
    px = gray.load()

    step_deg = 0.20
    n_bins = int(round((2.0 * max_abs_deg) / step_deg)) + 1
    hist_v = [0.0] * n_bins
    total_near_horiz_energy = 0.0
    total_near_vert_energy = 0.0

    y_lo = max(2, int(round(target_h * 0.08)))
    y_hi = min(target_h - 2, int(round(target_h * 0.88)))
    x_lo = max(2, int(round(target_w * 0.05)))
    x_hi = min(target_w - 2, int(round(target_w * 0.95)))

    for y in range(y_lo, y_hi):
        for x in range(x_lo, x_hi):
            gx = (
                (px[x + 1, y - 1] + 2 * px[x + 1, y] + px[x + 1, y + 1])
                - (px[x - 1, y - 1] + 2 * px[x - 1, y] + px[x - 1, y + 1])
            )
            gy = (
                (px[x - 1, y + 1] + 2 * px[x, y + 1] + px[x + 1, y + 1])
                - (px[x - 1, y - 1] + 2 * px[x, y - 1] + px[x + 1, y - 1])
            )
            mag = math.hypot(gx, gy)
            if mag < 44.0:
                continue
            w_val = mag * mag

            tx, ty = -float(gy), float(gx)
            if tx < 0.0:
                tx, ty = -tx, -ty
            if abs(math.degrees(math.atan2(ty, tx))) <= max_abs_deg:
                total_near_horiz_energy += w_val

            vx, vy = -float(gy), float(gx)
            if vy < 0.0:
                vx, vy = -vx, -vy
            ang_v = math.degrees(math.atan2(-vx, vy))
            if abs(ang_v) <= max_abs_deg:
                b_v = int(round((ang_v + max_abs_deg) / step_deg))
                if 0 <= b_v < n_bins:
                    hist_v[b_v] += w_val
                    total_near_vert_energy += w_val

    if total_near_vert_energy < max(1e5, 0.20 * total_near_horiz_energy):
        return 0.0

    est_v, ratio_v = _peak_from_angle_histogram(hist_v, max_abs_deg, step_deg, min_snr=2.35)
    if ratio_v < 2.35 or abs(est_v) < 0.8:
        return 0.0
    return round(est_v, 2)


def _rotate_and_crop_inscribed(img_rgb: Image.Image, angle_ccw_deg: float) -> Image.Image:
    """Rotate `img_rgb` counter-clockwise by `angle_ccw_deg` and crop to the exact maximum inscribed clean rectangle."""
    if abs(angle_ccw_deg) < 0.05:
        return img_rgb
    w, h = img_rgb.size
    a = math.radians(abs(angle_ccw_deg))
    sin_a, cos_a = math.sin(a), math.cos(a)

    rotated = img_rgb.rotate(angle_ccw_deg, resample=Image.Resampling.BICUBIC, expand=True)
    rw, rh = rotated.size

    if w <= 0 or h <= 0:
        return img_rgb
    width_is_longer = w >= h
    side_long, side_short = (float(w), float(h)) if width_is_longer else (float(h), float(w))

    if side_short <= 2.0 * sin_a * cos_a * side_long or abs(sin_a - cos_a) < 1e-4:
        x = 0.5 * side_short
        if width_is_longer:
            wr, hr = x / sin_a, x / cos_a
        else:
            wr, hr = x / cos_a, x / sin_a
    else:
        cos_2a = cos_a * cos_a - sin_a * sin_a
        wr = (w * cos_a - h * sin_a) / cos_2a
        hr = (h * cos_a - w * sin_a) / cos_2a

    cw = max(16, min(rw, int(math.floor(wr)) - 4))
    ch = max(16, min(rh, int(math.floor(hr)) - 4))
    cx0 = max(0, (rw - cw) // 2)
    cy0 = max(0, (rh - ch) // 2)
    return rotated.crop((cx0, cy0, cx0 + cw, cy0 + ch))


def _apply_gentle_broadcast_tone_polish(img_rgb: Image.Image) -> Image.Image:
    """Apply subtle non-destructive auto-levels, midtone contrast, natural vibrance, and crispness to unedited dumps."""
    gray = img_rgb.convert("L")
    hist = gray.histogram()
    total_px = max(1, sum(hist))
    lo_cut = total_px * 0.004
    hi_cut = total_px * 0.996

    acc = 0
    p_lo = 0
    for idx, cnt in enumerate(hist):
        acc += cnt
        if acc >= lo_cut:
            p_lo = idx
            break

    acc = 0
    p_hi = 255
    for idx, cnt in enumerate(hist):
        acc += cnt
        if acc >= hi_cut:
            p_hi = idx
            break

    out = img_rgb
    span = max(1, p_hi - p_lo)
    if span < 236 and p_hi > p_lo + 40:
        # Cap stretch gain at <= 1.16x so shadows/highlights never clip harshly
        raw_gain = 250.0 / float(span)
        gain = min(1.16, max(1.0, raw_gain))
        eff_lo = max(0.0, min(22.0, float(p_lo) * 0.75))
        lut_single = [int(max(0, min(255, round((i - eff_lo) * gain)))) for i in range(256)]
        out = out.point(lut_single * 3)

    out = ImageEnhance.Contrast(out).enhance(1.04)
    out = ImageEnhance.Color(out).enhance(1.05)
    out = out.filter(ImageFilter.UnsharpMask(radius=1.0, percent=36, threshold=3))
    return out


def ensure_polished_movie_still(
    src_path: Path,
    overlays_dir: Path,
    *,
    raw_dir: Path | None = None,
    crop_to_16x9: bool = True,
    enable_vision: bool = True,
) -> Path:
    """
    Auto-level crooked horizons (especially BleeqUP Rover head-tilt snapshots & unedited iPhone dumps),
    subject-crop landscape frames to `16:9`, and apply gentle broadcast tone polish — ONLY when the still
    was not already pre-edited/cropped to 16:9 by Alexander on iPhone or Lightroom Classic!
    Writes non-destructively to `<overlays_dir>/polished_<stem>.jpg`.
    """
    src_p = Path(src_path).expanduser().resolve()
    if not src_p.exists():
        return src_p
    if is_still_already_user_edited(src_p, raw_dir=raw_dir):
        return src_p

    overlays_dir = Path(overlays_dir).expanduser().resolve()
    overlays_dir.mkdir(parents=True, exist_ok=True)
    st = src_p.stat()
    is_iphone = is_iphone_camera_still(src_p, raw_dir=raw_dir)
    sig_payload = f"v3.41_polish:{src_p.name}:{st.st_size}:{int(st.st_mtime)}:16x9={int(crop_to_16x9)}:iph={int(is_iphone)}"
    sig_hash = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:16]
    out_p = overlays_dir / f"polished_{src_p.stem}.jpg"
    meta_p = overlays_dir / f".polished_{src_p.stem}.json"

    if out_p.exists() and out_p.stat().st_size > 4096 and meta_p.exists():
        try:
            m = json.loads(meta_p.read_text(encoding="utf-8"))
            if m.get("sig") == sig_hash:
                return out_p
        except Exception:
            pass

    with Image.open(src_p) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")

    w0, h0 = im.size
    if is_still_already_user_edited(src_p, raw_dir=raw_dir, w=w0, h=h0):
        return src_p

    # iPhone stills are shot with Apple's built-in gyro level ON — never auto-rotate onto perspective lines!
    tilt_deg = 0.0 if is_iphone else detect_still_horizon_tilt_deg(im)
    if abs(tilt_deg) >= 0.55:
        im = _rotate_and_crop_inscribed(im, tilt_deg)

    # Subject-aware 16:9 framing on landscape stills (protecting faces/humans/trail signs from head-chops)
    wc, hc = im.size
    cropped_16x9 = False
    if crop_to_16x9 and wc >= hc and abs((float(wc) / float(hc)) - (16.0 / 9.0)) > 0.025:
        focus_u, focus_v = 0.50, 0.47
        face_top_guard: float | None = None
        face_h_norm: float = 0.08
        if enable_vision:
            try:
                det_map = detect_still_subjects_batch([src_p], enable_vision=True)
                det = det_map.get(str(src_p)) or {}
                if any(det.get(k) for k in ("faces", "humans", "objects", "attention", "signs")):
                    anc = extract_story_anchors(det, wc, hc)
                    focus_u, focus_v = anc["primary"]
                    if anc.get("face_top_v") is not None:
                        face_top_guard = float(anc["face_top_v"])
                    if det.get("faces"):
                        face_h_norm = max(0.05, max(float(f.get("h", 0.08)) for f in det["faces"]))
                    if det.get("humans"):
                        hum_top = min(max(0.0, float(h_box["y"]) - 0.5 * float(h_box["h"])) for h_box in det["humans"])
                        face_top_guard = hum_top if face_top_guard is None else min(face_top_guard, hum_top)
            except Exception:
                pass

        target_ratio = 16.0 / 9.0
        if (float(wc) / float(hc)) < target_ratio:
            new_h = max(16, min(hc, int(round(wc / target_ratio))))
            cy = int(round(focus_v * hc))
            y0 = max(0, min(hc - new_h, cy - new_h // 2))
            if face_top_guard is not None:
                # Reserve full cycling-helmet + Ken Burns zoom headroom (~1.25x face height / >=14% viewport) above eyebrows!
                helmet_pad_px = max(int(round(0.145 * new_h)), int(round(1.25 * face_h_norm * hc)))
                min_top_px = max(0, int(round(face_top_guard * hc)) - helmet_pad_px)
                if y0 > min_top_px:
                    y0 = max(0, min(hc - new_h, min_top_px))
            im = im.crop((0, y0, wc, y0 + new_h))
        else:
            new_w = max(16, min(wc, int(round(hc * target_ratio))))
            cx = int(round(focus_u * wc))
            x0 = max(0, min(wc - new_w, cx - new_w // 2))
            im = im.crop((x0, 0, x0 + new_w, hc))
        cropped_16x9 = True

    im = _apply_gentle_broadcast_tone_polish(im)
    im.save(out_p, "JPEG", quality=95, subsampling=0)
    meta_p.write_text(
        json.dumps(
            {
                "sig": sig_hash,
                "source": src_p.name,
                "horizon_level_deg": tilt_deg,
                "cropped_16x9": cropped_16x9,
                "output_size": list(im.size),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return out_p


def _ensure_vision_binary() -> Path | None:
    try:
        cache_dir = get_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        cache_dir = Path("/tmp/agvs_cache")
        cache_dir.mkdir(parents=True, exist_ok=True)

    bin_path = cache_dir / "agvs_vision_saliency_v2"
    src_path = cache_dir / "agvs_vision_saliency_v2.swift"
    if bin_path.exists() and bin_path.stat().st_size > 10_000:
        return bin_path
    try:
        src_path.write_text(_SWIFT_VISION_SRC, encoding="utf-8")
        subprocess.run(
            ["swiftc", "-O", str(src_path), "-o", str(bin_path)],
            check=True,
            capture_output=True,
            timeout=45,
        )
        return bin_path if bin_path.exists() else None
    except Exception:
        return None


def _pil_edge_saliency_fallback(img_path: Path) -> dict[str, Any]:
    """Lightweight offline edge-density saliency fallback when Apple Vision is unavailable."""
    empty = {"faces": [], "humans": [], "objects": [], "attention": [], "signs": []}
    try:
        if not img_path.exists() or img_path.stat().st_size < 2048:
            return empty
        with Image.open(img_path) as raw:
            im = ImageOps.exif_transpose(raw).convert("L").resize((96, 72), Image.Resampling.BILINEAR)
        edges = im.filter(ImageFilter.FIND_EDGES)
        px = edges.load()
        total_w = 0.0
        sum_x = 0.0
        sum_y = 0.0
        for y in range(6, 66):
            for x in range(6, 90):
                w = float(px[x, y])
                if w > 28.0:
                    total_w += w
                    sum_x += w * ((x + 0.5) / 96.0)
                    sum_y += w * ((y + 0.5) / 72.0)
        if total_w > 0:
            cx = _clamp(sum_x / total_w, 0.20, 0.80)
            cy = _clamp(sum_y / total_w, 0.20, 0.80)
            return {
                "faces": [],
                "humans": [],
                "objects": [],
                "attention": [{"x": round(cx, 3), "y": round(cy, 3), "w": 0.45, "h": 0.45, "area": 0.2025}],
                "signs": [],
            }
    except Exception:
        pass
    return empty


def detect_still_subjects_batch(
    image_paths: list[Path],
    cache_file: Path | None = None,
    enable_vision: bool = True,
) -> dict[str, dict[str, Any]]:
    """
    Detect faces, human bodies, salient objects, attention centers, and landmark signage
    across a batch of still images using Apple Neural Engine Vision (cached on disk).
    """
    cache: dict[str, dict[str, Any]] = {}
    if cache_file and cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    results: dict[str, dict[str, Any]] = {}
    to_query: list[tuple[Path, str]] = []
    for p in image_paths:
        p_str = str(p)
        if not enable_vision or not p.exists():
            results[p_str] = {"faces": [], "humans": [], "objects": [], "attention": [], "signs": []}
            continue
        try:
            st = p.stat()
            if st.st_size < 4096:
                results[p_str] = {"faces": [], "humans": [], "objects": [], "attention": [], "signs": []}
                continue
            ckey = f"{p.name}:{st.st_size}:{int(st.st_mtime)}"
        except Exception:
            results[p_str] = {"faces": [], "humans": [], "objects": [], "attention": [], "signs": []}
            continue

        if ckey in cache:
            results[p_str] = cache[ckey]
        else:
            to_query.append((p, ckey))

    if to_query:
        vbin = _ensure_vision_binary()
        queried_ok = False
        if vbin is not None:
            try:
                cmd = [str(vbin)] + [str(p) for p, _ in to_query]
                proc = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
                parsed = json.loads(proc.stdout.strip() or "{}")
                for p, ckey in to_query:
                    det = parsed.get(str(p)) or _pil_edge_saliency_fallback(p)
                    cache[ckey] = det
                    results[str(p)] = det
                queried_ok = True
            except Exception:
                queried_ok = False
        if not queried_ok:
            for p, ckey in to_query:
                det = _pil_edge_saliency_fallback(p)
                cache[ckey] = det
                results[str(p)] = det

        if cache_file is not None:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
            except Exception:
                pass

    return results


def extract_story_anchors(det: dict[str, Any], src_w: int, src_h: int) -> dict[str, Any]:
    """
    Derive `primary` (u1, v1) and `secondary` (u0, v0) normalized [0..1] story anchors
    from Vision detections so Ken Burns motion reveals subjects naturally (e.g., Bike -> Face,
    Tripod -> Camera Screen, Couple Faces -> Trail Sign, Wine Glasses -> Resort Pool).
    """
    faces = det.get("faces") or []
    humans = det.get("humans") or []
    objs = det.get("objects") or []
    attn = det.get("attention") or []
    signs = det.get("signs") or []

    # 1. Multiple faces -> Couple / Group Portrait
    if len(faces) >= 2:
        tot_a = sum(max(1e-4, float(f.get("area", 0.01))) for f in faces)
        uf = sum(float(f["x"]) * max(1e-4, float(f.get("area", 0.01))) for f in faces) / tot_a
        vf = sum(float(f["y"]) * max(1e-4, float(f.get("area", 0.01))) for f in faces) / tot_a
        min_left = min(float(f["x"]) - float(f.get("w", 0.04)) * 0.5 for f in faces)
        max_right = max(float(f["x"]) + float(f.get("w", 0.04)) * 0.5 for f in faces)
        face_top = min(
            float(f["y"]) - float(f.get("h", 0.06)) * (1.45 if float(f.get("h", 0.06)) <= 0.11 else 0.98)
            for f in faces
        )
        face_bottom = max(float(f["y"]) + float(f.get("h", 0.06)) * 0.72 for f in faces)
        if humans:
            # Only incorporate a human box top when it stays within <= 0.12 above the face (never a wall painting above!)
            cand_htop = min(float(h["y"]) - float(h.get("h", 0.4)) * 0.50 for h in humans)
            if cand_htop >= face_top - 0.12:
                face_top = min(face_top, cand_htop)
        sec_u = _clamp(0.55 if uf < 0.48 else 0.45, 0.30, 0.70)
        sec_v = _clamp(vf + 0.14, 0.45, 0.66)
        return {
            "kind": "group_faces",
            "primary": (_clamp(uf, 0.20, 0.80), _clamp(vf + 0.03, 0.16, 0.68)),
            "secondary": (sec_u, sec_v),
            "face_top_v": max(0.0, face_top),
            "face_bottom_v": min(1.0, face_bottom),
            "face_left_u": max(0.0, min_left),
            "face_right_u": min(1.0, max_right),
            "group_span_w": max(0.10, max_right - min_left),
        }

    # 2. Single face -> Rider / Selfie / Portrait (often with bike, trail sign, or pavilion below!)
    if len(faces) == 1:
        f = faces[0]
        fx, fy = float(f["x"]), float(f["y"])
        fh = float(f.get("h", 0.07))
        # Distant cycling helmet shots (`fh <= 0.11`) need `1.45 * fh` above face center; close-up portraits (`fh > 0.11`)
        # use `0.98 * fh` so empty wall/paintings above hair never push the chin off the bottom of a 16:9 viewport!
        head_mult = 1.45 if fh <= 0.11 else 0.98
        face_top = max(0.0, fy - fh * head_mult)
        face_bottom = min(1.0, fy + fh * 0.74)
        body_bottom = fy + fh * 2.0
        sec_u = 0.54 if fx <= 0.5 else 0.46
        if humans:
            hm = humans[0]
            hm_top = max(0.0, float(hm["y"]) - float(hm.get("h", 0.4)) * 0.50)
            if hm_top >= face_top - 0.10:
                face_top = min(face_top, hm_top)
            body_bottom = max(body_bottom, float(hm["y"]) + float(hm.get("h", 0.4)) * 0.5)
            sec_u = float(hm["x"])
        if objs:
            ob = objs[0]
            body_bottom = max(body_bottom, float(ob["y"]) + float(ob.get("h", 0.4)) * 0.45)
            # Bias secondary anchor toward companion object (e.g., bicycle beside rider!)
            sec_u = _clamp(0.45 * sec_u + 0.55 * float(ob["x"]) + 0.35 * (float(ob["x"]) - fx), 0.24, 0.76)

        is_portrait_aspect = (src_w / max(1.0, float(src_h))) < 0.92
        has_lower_story = (not is_portrait_aspect) and ((body_bottom - fy) >= 0.32 or fy <= 0.28)
        prim_v = _clamp(fy if is_portrait_aspect else (fy + 0.07), 0.17, 0.56)
        sec_v = _clamp(max(fy + 0.44, min(0.76, body_bottom - 0.16)), 0.54, 0.78) if has_lower_story else _clamp(fy + 0.04, 0.38, 0.62)
        fw = float(f.get("w", 0.06))
        return {
            "kind": "single_person_full" if has_lower_story else "single_person_close",
            "primary": (_clamp(fx, 0.20, 0.80), prim_v),
            "secondary": (_clamp(sec_u, 0.24, 0.76), sec_v),
            "face_top_v": face_top,
            "face_bottom_v": face_bottom,
            "face_left_u": max(0.0, fx - fw * 0.50),
            "face_right_u": min(1.0, fx + fw * 0.50),
            "group_span_w": fw,
        }

    # 3. Two distinct objects separated vertically (e.g., IMG_9894: camera head on top of rescued mini-tripod!)
    if len(objs) >= 2:
        top_ob, bot_ob = sorted(objs[:2], key=lambda o: float(o["y"]))
        if abs(float(bot_ob["y"]) - float(top_ob["y"])) >= 0.25:
            return {
                "kind": "dual_objects_vertical",
                "primary": (_clamp(float(top_ob["x"]), 0.22, 0.78), _clamp(float(top_ob["y"]) + 0.05, 0.18, 0.46)),
                "secondary": (_clamp(float(bot_ob["x"]), 0.24, 0.76), _clamp(float(bot_ob["y"]) + 0.03, 0.54, 0.78)),
                "face_top_v": None,
                "group_span_w": 0.0,
            }

    # 4. Prominent readable landmark sign (when objectness isn't tightly focused elsewhere)
    if signs:
        sg = signs[0]
        sx, sy = float(sg["x"]), float(sg["y"])
        opp_x = _clamp(0.62 if sx < 0.45 else (0.38 if sx > 0.55 else 0.50), 0.28, 0.72)
        opp_y = _clamp(0.56 if sy < 0.45 else 0.42, 0.34, 0.66)
        return {
            "kind": "landmark_sign",
            "primary": (_clamp(sx, 0.18, 0.82), _clamp(sy, 0.22, 0.74)),
            "secondary": (opp_x, opp_y),
            "face_top_v": None,
            "group_span_w": 0.0,
        }

    # 5. Distinct off-center salient foreground/midground object (e.g., wine glasses, Red Jeep, golf carts)
    if objs:
        ob = objs[0]
        ox, oy = float(ob["x"]), float(ob["y"])
        ob_area = float(ob.get("area", 0.25))
        if ob_area <= 0.42 or abs(ox - 0.5) >= 0.10 or abs(oy - 0.5) >= 0.10:
            ax = float(attn[0]["x"]) if attn else 0.50
            ay = float(attn[0]["y"]) if attn else 0.46
            sec_x = _clamp(0.66 if ox < 0.46 else (0.34 if ox > 0.54 else ax), 0.26, 0.74)
            sec_y = _clamp(0.38 if oy > 0.55 else (0.62 if oy < 0.45 else ay), 0.32, 0.68)
            return {
                "kind": "salient_object",
                "primary": (_clamp(ox, 0.20, 0.80), _clamp(oy, 0.22, 0.76)),
                "secondary": (sec_x, sec_y),
                "face_top_v": None,
                "group_span_w": 0.0,
            }

    # 6. Wide scenic / architectural vista
    ax = float(attn[0]["x"]) if attn else 0.50
    ay = float(attn[0]["y"]) if attn else 0.46
    sec_x = 0.66 if ax <= 0.50 else 0.34
    sec_y = _clamp(0.60 if ay <= 0.48 else 0.38, 0.32, 0.68)
    return {
        "kind": "scenic_vista",
        "primary": (_clamp(ax, 0.24, 0.76), _clamp(ay, 0.28, 0.68)),
        "secondary": (sec_x, sec_y),
        "face_top_v": None,
        "group_span_w": 0.0,
    }


def solve_viewport_for_focus(
    u: float,
    v: float,
    zoom_mult: float,
    src_w: int,
    src_h: int,
    seq_w: int = 3840,
    seq_h: int = 2160,
    target_screen_xy: tuple[float, float] = (0.50, 0.50),
    face_top_v: float | None = None,
    face_bottom_v: float | None = None,
    face_left_u: float | None = None,
    face_right_u: float | None = None,
) -> tuple[float, tuple[float, float]]:
    """
    Convert normalized photo point (u, v) in [0..1]^2 and `zoom_mult >= 1.005` into
    FilmCraft `(scale_pct, (pos_x, pos_y))` guaranteed to cover `[0..seq_w] x [0..seq_h]`
    edge-to-edge with ZERO 1px black borders while protecting head, chin, and left/right outer face edges!
    """
    min_cover_scale = max(seq_w / max(1, src_w), seq_h / max(1, src_h)) * 100.0
    eff_zoom = max(1.006, float(zoom_mult))
    if face_left_u is not None and face_right_u is not None and (face_right_u - face_left_u) > 0.05:
        max_horiz_scale = (0.955 * seq_w) / max(1.0, (float(face_right_u) - float(face_left_u)) * src_w) * 100.0
        max_horiz_zoom = max(1.006, max_horiz_scale / max(1e-6, min_cover_scale))
        eff_zoom = min(eff_zoom, max_horiz_zoom)
    scale_pct = round(min_cover_scale * eff_zoom, 2)
    k = scale_pct / 100.0
    wr = src_w * k
    hr = src_h * k

    tx, ty = float(target_screen_xy[0]) * seq_w, float(target_screen_xy[1]) * seq_h
    pos_x = tx - k * (float(u) - 0.5) * src_w
    pos_y = ty - k * (float(v) - 0.5) * src_h

    # Ensure outer left/right faces (e.g. wide 2-person restaurant selfies like IMG_0110) never clip off X bezels
    if face_left_u is not None and face_right_u is not None:
        left_screen_x = pos_x + k * (float(face_left_u) - 0.5) * src_w
        right_screen_x = pos_x + k * (float(face_right_u) - 0.5) * src_w
        min_face_x = 0.018 * seq_w
        max_face_x = 0.982 * seq_w
        if (right_screen_x - left_screen_x) > (max_face_x - min_face_x):
            pos_x += (0.50 * seq_w - 0.5 * (left_screen_x + right_screen_x))
        else:
            if left_screen_x < min_face_x:
                pos_x += (min_face_x - left_screen_x)
            right_after = pos_x + k * (float(face_right_u) - 0.5) * src_w
            if right_after > max_face_x:
                pos_x -= (right_after - max_face_x)

    # Ensure top of face/helmet has full cycling-helmet headroom (~1.18x face height) AND chin stays <= 89.5% screen height
    if face_top_v is not None and face_bottom_v is not None:
        head_screen_y = pos_y + k * (float(face_top_v) - 0.5) * src_h
        chin_screen_y = pos_y + k * (float(face_bottom_v) - 0.5) * src_h
        face_px_span = max(0.0, chin_screen_y - head_screen_y)
        min_head_y = min(0.24 * seq_h, max(0.115 * seq_h, 1.18 * face_px_span))
        max_chin_y = 0.895 * seq_h
        avail_span = max_chin_y - min_head_y
        if face_px_span > avail_span:
            # Close-up / 3:4 portrait where head-to-chin is tall: center [face_top_v .. face_bottom_v] cleanly!
            mid_face_y = 0.5 * (head_screen_y + chin_screen_y)
            pos_y += (0.485 * seq_h - mid_face_y)
        else:
            if head_screen_y < min_head_y:
                pos_y += (min_head_y - head_screen_y)
            chin_after = pos_y + k * (float(face_bottom_v) - 0.5) * src_h
            if chin_after > max_chin_y:
                pos_y -= (chin_after - max_chin_y)
    elif face_top_v is not None:
        head_screen_y = pos_y + k * (float(face_top_v) - 0.5) * src_h
        min_head_y = 0.085 * seq_h
        if head_screen_y < min_head_y:
            pos_y += (min_head_y - head_screen_y)
    elif face_bottom_v is not None:
        chin_screen_y = pos_y + k * (float(face_bottom_v) - 0.5) * src_h
        max_chin_y = 0.895 * seq_h
        if chin_screen_y > max_chin_y:
            pos_y -= (chin_screen_y - max_chin_y)

    min_px = seq_w - wr / 2.0
    max_px = wr / 2.0
    min_py = seq_h - hr / 2.0
    max_py = hr / 2.0

    pos_x = round(_clamp(pos_x, min_px, max_px), 1)
    pos_y = round(_clamp(pos_y, min_py, max_py), 1)
    return scale_pct, (pos_x, pos_y)


def choose_ken_burns_style(
    anchors: dict[str, Any],
    src_w: int,
    src_h: int,
    recent_styles: list[str],
    cut_index: int = 0,
    explicit_style: str | None = None,
) -> str:
    """Rank the 7 Ken Burns styles for this still's subject geometry while forbidding consecutive repeats."""
    if explicit_style and explicit_style in KEN_BURNS_STYLES:
        return explicit_style

    kind = anchors.get("kind", "scenic_vista")
    u1, v1 = anchors["primary"]
    u0, v0 = anchors["secondary"]
    aspect = src_w / max(1.0, float(src_h))
    has_tall_headroom = aspect <= 1.62  # 4:3 (1.33), 3:2 (1.50), 16:10 (1.60), or 3:4 portrait (0.75)

    scores: dict[str, float] = {s: 1.0 for s in KEN_BURNS_STYLES}

    if kind == "single_person_full":
        scores["tilt_up_reveal"] += 9.0
        scores["pull_out_from_subject"] += 5.5
        scores["diagonal_reveal_in"] += 4.0
    elif kind == "dual_objects_vertical":
        scores["tilt_up_reveal"] += 8.5
        scores["tilt_down_discover"] += 6.5
        scores["pull_out_from_subject"] += 5.0
    elif kind == "group_faces":
        scores["pull_out_from_subject"] += 8.5
        scores["push_in_to_subject"] += 6.0
        scores["pan_left_to_right"] += 4.5
    elif kind == "landmark_sign":
        scores["push_in_to_subject"] += 7.5
        scores["pull_out_from_subject"] += 6.5
        scores["diagonal_reveal_in"] += 6.0
    elif kind == "salient_object":
        if u1 < 0.44:
            scores["pan_left_to_right"] += 7.0
            scores["diagonal_reveal_in"] += 7.2
            scores["push_in_to_subject"] += 6.2
        elif u1 > 0.56:
            scores["pan_right_to_left"] += 7.0
            scores["push_in_to_subject"] += 6.8
            scores["pull_out_from_subject"] += 5.8
        else:
            scores["push_in_to_subject"] += 6.8
            scores["pull_out_from_subject"] += 6.4
            if has_tall_headroom:
                scores["tilt_down_discover"] += 6.2
                scores["tilt_up_reveal"] += 5.8
    else:  # scenic_vista
        if cut_index % 2 == 0:
            scores["pan_right_to_left"] += 6.8
            scores["pan_left_to_right"] += 6.2
        else:
            scores["pan_left_to_right"] += 6.8
            scores["pan_right_to_left"] += 6.2
        if has_tall_headroom:
            scores["tilt_down_discover"] += 6.4
            scores["tilt_up_reveal"] += 5.6
        scores["push_in_to_subject"] += 5.2
        scores["pull_out_from_subject"] += 5.0

    if not has_tall_headroom and abs(v1 - v0) < 0.18:
        # 16:9 native stills have less raw vertical room unless zoomed in; slightly favor push/pull/pan
        scores["tilt_up_reveal"] -= 1.5
        scores["tilt_down_discover"] -= 1.5

    # Small deterministic tie-breaker rotation across cut_index so equal-type scenes vary organically
    rot_bonus_style = KEN_BURNS_STYLES[cut_index % len(KEN_BURNS_STYLES)]
    scores[rot_bonus_style] += 0.85

    # Strict Anti-Repetition Penalty: forbid last style (-100) and strongly penalize 2nd-last (-6.5)
    if recent_styles:
        scores[recent_styles[-1]] -= 100.0
    if len(recent_styles) >= 2:
        scores[recent_styles[-2]] -= 6.5
    if len(recent_styles) >= 3:
        scores[recent_styles[-3]] -= 2.5

    return max(KEN_BURNS_STYLES, key=lambda s: scores[s])


def build_ken_burns_keyframes(
    style: str,
    anchors: dict[str, Any],
    duration_s: float,
    src_w: int,
    src_h: int,
    seq_w: int = 3840,
    seq_h: int = 2160,
    source_in_s: float = STILL_PREROLL_S,
    handle_pad_s: float = STILL_HANDLE_PAD_S,
) -> tuple[dict[str, Any], str]:
    """
    Build a FilmCraft `motion` effect dict with full-bleed 16:9 edge-to-edge subject choreography
    and extended pre/post transition handles so movement glides seamlessly across dissolves.
    """
    u1, v1 = anchors["primary"]
    u0, v0 = anchors["secondary"]
    face_top_v = anchors.get("face_top_v")
    face_bottom_v = anchors.get("face_bottom_v")
    face_left_u = anchors.get("face_left_u")
    face_right_u = anchors.get("face_right_u")
    f_bounds = {
        "face_top_v": face_top_v,
        "face_bottom_v": face_bottom_v,
        "face_left_u": face_left_u,
        "face_right_u": face_right_u,
    }
    group_span_w = float(anchors.get("group_span_w", 0.0) or 0.0)
    aspect = src_w / max(1.0, float(src_h))
    is_tall = aspect <= 1.62

    # Cap max zoom to calm documentary cadence (1.18x default, 1.07x on 3:4 vertical portraits whose 16:9 cover
    # already magnifies height ~2x) so faces/chins never clip, unless an explicit director zoom is requested.
    max_close_z = 1.07 if aspect < 0.92 else 1.18
    if group_span_w > 0.35:
        max_close_z = max(1.06 if aspect < 0.92 else 1.08, min(max_close_z, 0.78 / max(0.35, group_span_w)))
    if anchors.get("zoom_end") is not None and style != "pull_out_from_subject":
        max_close_z = max(1.02, float(anchors["zoom_end"]))
    z_start_override = float(anchors["zoom_start"]) if anchors.get("zoom_start") is not None else None
    target_xy_override = anchors.get("target_screen_xy")

    if style == "chart_focus_push":
        s0, p0 = solve_viewport_for_focus(0.50, 0.50, 1.006, src_w, src_h, seq_w, seq_h)
        s1, p1 = solve_viewport_for_focus(0.56, 0.46, 1.075, src_w, src_h, seq_w, seq_h)
    elif style == "tilt_up_reveal":
        low_v = max(v0, 0.72 if is_tall else 0.64)
        high_v = min(v1, 0.22 if is_tall else 0.30)
        z_start = 1.24 if is_tall else 1.26
        if face_top_v is not None and face_top_v < 0.09:
            # Waist-up portrait reveal: zoom IN slightly at top so the sky margin above the helmet
            # is magnified cleanly (never squeezed thin against the top bezel!)
            z_end = 1.44 if is_tall else 1.26
            end_tx = 0.45 if u1 < 0.42 else (0.55 if u1 > 0.58 else 0.50)
            end_ty = 0.34
        else:
            z_end = 1.05 if is_tall else 1.12
            end_tx = 0.50
            end_ty = 0.40
        s0, p0 = solve_viewport_for_focus(u0, low_v, z_start, src_w, src_h, seq_w, seq_h, target_screen_xy=(0.50, 0.54))
        s1, p1 = solve_viewport_for_focus(
            u1, high_v, z_end, src_w, src_h, seq_w, seq_h,
            target_screen_xy=(end_tx, end_ty), **f_bounds,
        )
    elif style == "tilt_down_discover":
        high_v = min(v0 if v0 < v1 else 0.26, 0.30)
        low_v = min(0.58, max(v1 if v1 > 0.46 else 0.56, 0.52))
        z_start = (1.07 if aspect < 0.92 else 1.16) if is_tall else 1.22
        z_end = (1.02 if aspect < 0.92 else 1.06) if is_tall else 1.10
        s0, p0 = solve_viewport_for_focus(
            u0, high_v, z_start, src_w, src_h, seq_w, seq_h,
            target_screen_xy=(0.50, 0.42), **f_bounds,
        )
        s1, p1 = solve_viewport_for_focus(
            u1, low_v, z_end, src_w, src_h, seq_w, seq_h,
            target_screen_xy=(0.50, 0.52), **f_bounds,
        )
    elif style == "pull_out_from_subject":
        pull_z0 = z_start_override if z_start_override is not None else max_close_z
        pull_z1 = max(1.006, float(anchors["zoom_end"])) if anchors.get("zoom_end") is not None else 1.015
        if pull_z0 < pull_z1:
            pull_z0, pull_z1 = pull_z1, pull_z0
        start_txy = tuple(target_xy_override) if target_xy_override else (0.50, 0.44 if face_bottom_v is None else 0.49)
        s0, p0 = solve_viewport_for_focus(
            u1, v1, pull_z0, src_w, src_h, seq_w, seq_h,
            target_screen_xy=start_txy, **f_bounds,
        )
        if pull_z1 <= 1.012 and z_start_override is not None and face_top_v is None:
            mid_u, mid_v = 0.50, 0.50
            end_txy = (0.50, 0.50)
        else:
            mid_u = 0.5 * u1 + 0.5 * 0.50
            mid_v = _clamp(0.55 * v1 + 0.45 * 0.50, 0.28, 0.62)
            end_txy = (0.50, 0.48 if face_bottom_v is None else 0.50)
        s1, p1 = solve_viewport_for_focus(
            mid_u, mid_v, pull_z1, src_w, src_h, seq_w, seq_h,
            target_screen_xy=end_txy, **f_bounds,
        )
    elif style == "push_in_to_subject":
        push_u0 = u0 if anchors.get("explicit_start") else (0.5 * u0 + 0.5 * 0.50)
        push_v0 = v0 if anchors.get("explicit_start") else _clamp(v0, 0.34, 0.62)
        push_z0 = z_start_override if z_start_override is not None else 1.02
        push_txy = tuple(target_xy_override) if target_xy_override else (0.50, 0.45 if face_bottom_v is None else 0.49)
        s0, p0 = solve_viewport_for_focus(
            push_u0, push_v0, push_z0, src_w, src_h, seq_w, seq_h,
            **f_bounds,
        )
        s1, p1 = solve_viewport_for_focus(
            u1, v1, max_close_z, src_w, src_h, seq_w, seq_h,
            target_screen_xy=push_txy, **f_bounds,
        )
    elif style == "pan_left_to_right":
        if anchors.get("explicit_start"):
            left_u, left_v = _clamp(u0, 0.12, 0.88), _clamp(v0, 0.18, 0.84)
            right_u, right_v = _clamp(u1, 0.12, 0.88), _clamp(v1, 0.18, 0.84)
        else:
            left_u = min(0.36, u1 if u1 < 0.48 else u0)
            right_u = max(0.64, u0 if u1 < 0.48 else u1)
            left_v = _clamp(v1 if u1 <= u0 else v0, 0.30, 0.65)
            right_v = _clamp(v0 if u1 <= u0 else v1, 0.30, 0.65)
        pan_z0 = z_start_override if z_start_override is not None else (1.07 if aspect < 0.92 else 1.14)
        pan_z1 = float(anchors["zoom_end"]) if anchors.get("zoom_end") is not None else (1.04 if aspect < 0.92 else 1.08)
        pan_txy = tuple(target_xy_override) if target_xy_override else (0.50, 0.50)
        s0, p0 = solve_viewport_for_focus(
            left_u, left_v, pan_z0, src_w, src_h, seq_w, seq_h,
            target_screen_xy=pan_txy, **f_bounds,
        )
        s1, p1 = solve_viewport_for_focus(
            right_u, right_v, pan_z1, src_w, src_h, seq_w, seq_h,
            target_screen_xy=pan_txy, **f_bounds,
        )
    elif style == "pan_right_to_left":
        if anchors.get("explicit_start"):
            right_u, right_v = _clamp(u0, 0.12, 0.88), _clamp(v0, 0.18, 0.84)
            left_u, left_v = _clamp(u1, 0.12, 0.88), _clamp(v1, 0.18, 0.84)
        else:
            right_u = max(0.64, u1 if u1 > 0.52 else u0)
            left_u = min(0.36, u0 if u1 > 0.52 else u1)
            right_v = _clamp(v1 if u1 >= u0 else v0, 0.30, 0.65)
            left_v = _clamp(v0 if u1 >= u0 else v1, 0.30, 0.65)
        pan_z0 = z_start_override if z_start_override is not None else (1.07 if aspect < 0.92 else 1.14)
        pan_z1 = float(anchors["zoom_end"]) if anchors.get("zoom_end") is not None else (1.04 if aspect < 0.92 else 1.08)
        pan_txy = tuple(target_xy_override) if target_xy_override else (0.50, 0.50)
        s0, p0 = solve_viewport_for_focus(
            right_u, right_v, pan_z0, src_w, src_h, seq_w, seq_h,
            target_screen_xy=pan_txy, **f_bounds,
        )
        s1, p1 = solve_viewport_for_focus(
            left_u, left_v, pan_z1, src_w, src_h, seq_w, seq_h,
            target_screen_xy=pan_txy, **f_bounds,
        )
    else:  # diagonal_reveal_in
        start_u = _clamp(0.72 if u1 < 0.50 else 0.28, 0.22, 0.78)
        start_v = _clamp(0.66 if v1 < 0.50 else 0.34, 0.26, 0.72)
        s0, p0 = solve_viewport_for_focus(
            start_u, start_v, 1.02 if aspect < 0.92 else 1.06, src_w, src_h, seq_w, seq_h,
            **f_bounds,
        )
        s1, p1 = solve_viewport_for_focus(
            u1, v1, max_close_z, src_w, src_h, seq_w, seq_h,
            target_screen_xy=(0.50, 0.45 if face_bottom_v is None else 0.49),
            **f_bounds,
        )

    # 5-Keyframe Smooth Reveal + Mandatory Post-Reveal Landing Hold:
    # 1) Brief start settle (`start_hold_s`) so viewer registers initial anchor after incoming dissolve;
    # 2) Main travel (`74%` of move duration covering `90%` of distance);
    # 3) Fluid-head deceleration (`26%` of move duration settling smoothly onto `(p1, s1)`);
    # 4) Mandatory Post-Reveal Landing Hold (`36%` of clip duration, `1.30s..3.80s`) so revealed faces/landmarks
    #    never cut away abruptly upon arrival, with zero spline overshoot!
    dur_f = max(1.2, float(duration_s))
    start_hold_s = _clamp(dur_f * 0.08, 0.18, 0.42)
    end_hold_s = _clamp(dur_f * 0.36, 1.30, 3.80) if dur_f >= 3.0 else max(0.85, dur_f * 0.33)
    t_pre_s = max(0.0, float(source_in_s) - float(handle_pad_s))
    t_launch_s = float(source_in_s) + start_hold_s
    t_arrive_s = float(source_in_s) + max(start_hold_s + 0.95, dur_f - end_hold_s)
    t_decel_s = t_launch_s + 0.74 * (t_arrive_s - t_launch_s)
    t_post_s = float(source_in_s) + dur_f + float(handle_pad_s)

    s_mid = round(s0 + 0.90 * (s1 - s0), 2)
    k_mid = s_mid / 100.0
    wr_mid, hr_mid = src_w * k_mid, src_h * k_mid
    p_mid = (
        round(_clamp(p0[0] + 0.90 * (p1[0] - p0[0]), seq_w - wr_mid / 2.0, wr_mid / 2.0), 1),
        round(_clamp(p0[1] + 0.90 * (p1[1] - p0[1]), seq_h - hr_mid / 2.0, hr_mid / 2.0), 1),
    )

    knot_list = [
        (int(round(t_pre_s * TICKS_PER_SEC)), p0, s0),
        (int(round(t_launch_s * TICKS_PER_SEC)), p0, s0),
        (int(round(t_decel_s * TICKS_PER_SEC)), p_mid, s_mid),
        (int(round(t_arrive_s * TICKS_PER_SEC)), p1, s1),
        (int(round(t_post_s * TICKS_PER_SEC)), p1, s1),
    ]
    pos_keyframes = [
        {"time": tt, "value": {"Vec2": {"x": float(pp[0]), "y": float(pp[1])}}, "interp": "Linear", "in_influence": 1 / 3, "out_influence": 1 / 3}
        for tt, pp, _ss in knot_list
    ]
    scale_keyframes = [
        {"time": tt, "value": {"Float": float(ss)}, "interp": "Linear", "in_influence": 1 / 3, "out_influence": 1 / 3}
        for tt, _pp, ss in knot_list
    ]
    effect = {
        "effect": "motion",
        "enabled": True,
        "params": {
            "position": {"value": {"Vec2": {"x": float(p0[0]), "y": float(p0[1])}}, "keyframes": pos_keyframes},
            "scale": {"value": {"Float": float(s0)}, "keyframes": scale_keyframes},
            "scale_width": {"value": {"Float": 100.0}},
            "uniform_scale": {"value": {"Bool": True}},
            "rotation": {"value": {"Float": 0.0}},
            "anchor": {"value": {"Vec2": {"x": src_w / 2.0, "y": src_h / 2.0}}},
            "anti_flicker": {"value": {"Float": 0.0}},
        },
    }
    return effect, style


def _is_flashback_cut(cut: dict[str, Any]) -> bool:
    if cut.get("is_flashback"):
        return True
    desc = str(cut.get("desc") or "").lower()
    src = str(cut.get("source") or "")
    if "flashback" in desc or any(yr in desc for yr in ("2021", "2020", "197", "198", "199")):
        return True
    if src.startswith(("P11", "76", "80", "81", "82", "83", "84")):
        return True
    return False


def _make_transition_effect(kind: str, seed_idx: int = 0) -> dict[str, Any]:
    """Return FilmCraft v17+ native GPU VideoTransition effect payload."""
    if kind == "light_leak":
        return {
            "effect": "light_leak",
            "enabled": True,
            "params": {
                "amount": {"value": {"Float": 62.0}},
                "color": {"value": {"Color": [1.0, 0.62, 0.24, 1.0]}},
                "seed": {"value": {"Float": float(1 + (seed_idx % 7))}},
            },
        }
    if kind == "light_sweep":
        # Retired: bright diagonal white line across faces looks harsh/unappealing; map cleanly to organic luma_fade.
        return {
            "effect": "luma_fade",
            "enabled": True,
            "params": {
                "source": {"value": {"Choice": seed_idx % 2}},
                "softness": {"value": {"Float": 38.0}},
                "invert": {"value": {"Bool": False}},
            },
        }
    if kind == "lens_blur":
        return {
            "effect": "lens_blur",
            "enabled": True,
            "params": {
                "radius": {"value": {"Float": 18.0}},
            },
        }
    if kind == "cross_zoom":
        return {
            "effect": "cross_zoom",
            "enabled": True,
            "params": {
                "center": {"value": {"Vec2": {"x": None, "y": None}}},
                "strength": {"value": {"Float": 42.0}},
            },
        }
    if kind == "film_roll":
        # Direction Choice: 1 (East), 3 (West), 0 (North), 2 (South) — alternate subtle 35mm film-gate roll
        direction = (3, 1, 2, 0)[seed_idx % 4]
        return {
            "effect": "film_roll",
            "enabled": True,
            "params": {
                "direction": {"value": {"Choice": direction}},
                "gap": {"value": {"Float": 28.0}},
                "gap_color": {"value": {"Color": [0.04, 0.035, 0.03, 1.0]}},
                "motion_blur": {"value": {"Float": 48.0}},
            },
        }
    if kind == "whip":
        direction = 3 if (seed_idx % 2 == 0) else 1
        return {
            "effect": "whip",
            "enabled": True,
            "params": {
                "blur": {"value": {"Float": 72.0}},
                "direction": {"value": {"Choice": direction}},
            },
        }
    if kind == "luma_fade":
        return {
            "effect": "luma_fade",
            "enabled": True,
            "params": {
                "source": {"value": {"Choice": seed_idx % 2}},
                "softness": {"value": {"Float": 34.0}},
                "invert": {"value": {"Bool": False}},
            },
        }
    if kind == "blur_dissolve":
        return {
            "effect": "blur_dissolve",
            "enabled": True,
            "params": {"blur": {"value": {"Float": 28.0}}},
        }
    if kind == "push":
        # Alternate East (1) / West (3) horizontal travelogue push
        direction = 1 if (seed_idx % 2 == 0) else 3
        return {
            "effect": "push",
            "enabled": True,
            "params": {
                "direction": {"value": {"Choice": direction}},
                "motion_blur": {"value": {"Float": 45.0}},
            },
        }
    if kind == "slide":
        direction = 1 if (seed_idx % 2 == 0) else 3
        return {
            "effect": "slide",
            "enabled": True,
            "params": {
                "direction": {"value": {"Choice": direction}},
                "motion_blur": {"value": {"Float": 45.0}},
            },
        }
    if kind == "soft_wipe":
        angle = 90.0 if (seed_idx % 2 == 0) else 270.0
        return {
            "effect": "soft_wipe",
            "enabled": True,
            "params": {
                "angle": {"value": {"Float": angle}},
                "feather": {"value": {"Float": 420.0}},
            },
        }
    if kind == "dip_to_black":
        return {"effect": "dip_to_black", "enabled": True, "params": {}}
    if kind == "film_dissolve":
        return {"effect": "film_dissolve", "enabled": True, "params": {}}
    return {"effect": "cross_dissolve", "enabled": True, "params": {}}


_STILL_TO_STILL_CYCLE: tuple[str, ...] = (
    "film_dissolve",
    "lens_blur",
    "luma_fade",
    "film_roll",
    "cross_dissolve",
)

_VIDEO_STILL_CYCLE: tuple[str, ...] = (
    "lens_blur",
    "luma_fade",
    "film_dissolve",
    "cross_zoom",
    "cross_dissolve",
)

_FLASHBACK_CYCLE: tuple[str, ...] = (
    "light_leak",
    "film_roll",
    "lens_blur",
    "luma_fade",
    "film_dissolve",
)


def plan_v1_transitions(
    cuts_spec: list[dict[str, Any]],
    v1_items: list[dict[str, Any]],
    file_durations_s: dict[int, float],
    next_id_start: int,
) -> tuple[list[dict[str, Any]], int]:
    """
    Build varied, handle-safe FilmCraft v17 `V1` video transitions across still boundaries,
    flashbacks, Then-&-Now match cuts, and explicit `transition_in` specs, plus the closing
    `1.5s` `EndAtCut` `dip_to_black` on the final clip.
    """
    ticks_per_frame = TICKS_PER_SEC // 30
    transitions: list[dict[str, Any]] = []
    next_id = int(next_id_start)
    if not v1_items:
        return transitions, next_id

    s2s_idx = 0
    vs_idx = 0
    fb_idx = 0
    last_tr_kind = ""

    n = min(len(cuts_spec), len(v1_items))
    for i in range(n - 1):
        cut_a = cuts_spec[i]
        cut_b = cuts_spec[i + 1]
        item_a = v1_items[i]
        item_b = v1_items[i + 1]

        src_a = str(cut_a.get("source") or "")
        src_b = str(cut_b.get("source") or "")
        still_a = bool(cut_a.get("is_still", False))
        still_b = bool(cut_b.get("is_still", False))

        explicit_tr = cut_b.get("transition_in")
        if explicit_tr in ("none", "cut", False):
            continue

        # Bookend boundaries stay crisp unless explicitly overridden
        if explicit_tr is None and (src_a.startswith("bookend_") or src_b.startswith("bookend_")):
            continue

        tr_kind: str | None = None
        tr_frames = 15

        if isinstance(explicit_tr, str) and explicit_tr.strip():
            tr_kind = explicit_tr.strip().lower()
            tr_frames = int(round(float(cut_b.get("transition_dur_s", 0.53)) * 30))
        elif isinstance(explicit_tr, dict):
            tr_kind = str(explicit_tr.get("effect", "cross_dissolve")).strip().lower()
            tr_frames = int(round(float(explicit_tr.get("dur_s", 0.53)) * 30))
        elif still_a or still_b:
            fb_a = _is_flashback_cut(cut_a)
            fb_b = _is_flashback_cut(cut_b)
            desc_b = str(cut_b.get("desc") or "").lower()

            if still_a and still_b and ("match-cut" in desc_b or "same sign" in desc_b or (fb_a and not fb_b)):
                tr_kind = "film_dissolve"
                tr_frames = 24
            elif fb_b and not fb_a:
                tr_kind = _FLASHBACK_CYCLE[fb_idx % len(_FLASHBACK_CYCLE)]
                fb_idx += 1
                tr_frames = 24
            elif still_a and still_b:
                cand = _STILL_TO_STILL_CYCLE[s2s_idx % len(_STILL_TO_STILL_CYCLE)]
                s2s_idx += 1
                if cand == last_tr_kind:
                    cand = _STILL_TO_STILL_CYCLE[s2s_idx % len(_STILL_TO_STILL_CYCLE)]
                    s2s_idx += 1
                tr_kind = cand
                tr_frames = 22
            elif still_a and not still_b:
                # Exiting a still into moving video rotates across distinct ~0.85s cinema transitions (zero consecutive repeats!)
                st_to_vid_cycle = ("luma_fade", "lens_blur", "film_dissolve", "cross_zoom", "cross_dissolve")
                cand = st_to_vid_cycle[vs_idx % len(st_to_vid_cycle)]
                vs_idx += 1
                if cand == last_tr_kind:
                    cand = st_to_vid_cycle[vs_idx % len(st_to_vid_cycle)]
                    vs_idx += 1
                tr_kind = cand
                tr_frames = 25
            else:
                cand = _VIDEO_STILL_CYCLE[vs_idx % len(_VIDEO_STILL_CYCLE)]
                vs_idx += 1
                if cand == last_tr_kind:
                    cand = _VIDEO_STILL_CYCLE[vs_idx % len(_VIDEO_STILL_CYCLE)]
                    vs_idx += 1
                tr_kind = cand
                tr_frames = 21

        if not tr_kind:
            continue

        # Clamp transition duration so it never exceeds 35% of either adjacent clip
        min_adj_frames = min(item_a["duration"], item_b["duration"]) // ticks_per_frame
        tr_frames = max(6, min(tr_frames, int(min_adj_frames * 0.35)))
        if tr_frames < 6:
            continue

        tr_ticks = tr_frames * ticks_per_frame
        half_s = (tr_frames / 2.0) / 30.0
        full_s = tr_frames / 30.0
        cut_ticks = item_b["start"]

        # Verify real media handles on Movie clips so transitions NEVER hit freeze-frames or out-of-range frames
        cnum_a = int(cut_a["cut_num"])
        cnum_b = int(cut_b["cut_num"])
        src_in_a = float(cut_a.get("src_in", 0.0))
        dur_a = float(cut_a.get("dur", 0.0))
        src_in_b = float(cut_b.get("src_in", 0.0))
        max_dur_a = file_durations_s.get(cnum_a, src_in_a + dur_a + 5.0)

        a_tail_avail = 99.0 if still_a else max(0.0, max_dur_a - (src_in_a + dur_a))
        b_head_avail = 99.0 if still_b else max(0.0, src_in_b)

        align = "CenterAtCut"
        start_ticks = max(0, cut_ticks - tr_ticks // 2)
        if a_tail_avail >= half_s and b_head_avail >= half_s:
            align = "CenterAtCut"
            start_ticks = max(0, cut_ticks - tr_ticks // 2)
        elif b_head_avail < half_s and a_tail_avail >= full_s:
            align = "EndAtCut"
            start_ticks = max(item_a["start"], cut_ticks - tr_ticks)
        elif a_tail_avail < half_s and b_head_avail >= full_s:
            align = "StartAtCut"
            start_ticks = cut_ticks
        else:
            # Shrink transition symmetrically to available handle if possible
            safe_half_frames = int(min(a_tail_avail, b_head_avail) * 30)
            if safe_half_frames >= 4:
                tr_frames = safe_half_frames * 2
                tr_ticks = tr_frames * ticks_per_frame
                align = "CenterAtCut"
                start_ticks = max(0, cut_ticks - tr_ticks // 2)
            elif still_b and not still_a:
                align = "StartAtCut"
                start_ticks = cut_ticks
            elif still_a and not still_b:
                align = "EndAtCut"
                start_ticks = max(item_a["start"], cut_ticks - tr_ticks)
            else:
                continue

        transitions.append({
            "id": next_id,
            "effect": _make_transition_effect(tr_kind, seed_idx=i),
            "start": start_ticks,
            "duration": tr_ticks,
            "from": item_a["id"],
            "to": item_b["id"],
            "align": align,
            "reverse": False,
        })
        next_id += 1
        last_tr_kind = tr_kind

    # Always append the signature 1.5s EndAtCut Dip-to-Black on the final clip
    last_clip = v1_items[-1]
    last_end_ticks = last_clip["start"] + last_clip["duration"]
    fade_ticks = min(int(1.5 * TICKS_PER_SEC), max(ticks_per_frame * 6, last_clip["duration"] // 2))
    transitions.append({
        "id": next_id,
        "effect": {"effect": "dip_to_black", "enabled": True, "params": {}},
        "start": max(last_clip["start"], last_end_ticks - fade_ticks),
        "duration": fade_ticks,
        "from": last_clip["id"],
        "to": None,
        "align": "EndAtCut",
        "reverse": False,
    })
    next_id += 1
    return transitions, next_id
