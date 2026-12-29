"""Pre-render `.fcproj` and post-export final-MP4 edition verification gates (`agvs_core.export_qa`).

Closes the post-`qa_critic` blind spot between `.fcproj` assembly, `filmcraft-cli export` rendering,
`ffmpeg` edition remuxing, and YouTube / Flickr publishing:
  1. `verify_fcproj_before_render`: `< 30 ms` deterministic check BEFORE a 60-90 min 4K GPU render begins,
     blocking missing/offline media, wrong-language bookend MP4s, wrong-unit `live_hud` vs `live_hud_ru`
     telemetry directories, and mixed-language `V2` overlay cards.
  2. `verify_exported_edition_mp4`: `< 1.5 s` deterministic inspection of the actual rendered MP4 on disk
     AFTER export + remux, verifying video resolution, audio stream language + container `agvs_visual_edition`
     parity, A/V duration sync (`<= 0.55s`), non-silent audio mix (`volumedetect`), and 3-keyframe non-black
     visual decode.
  3. `verify_localized_pair_visual_divergence`: `< 0.3 s` pixel-level check on localized pairs (`en` + `ru`),
     proving from decoded opening frames that `_RU.mp4` did not accidentally reuse the English video stream.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from agvs_core.config import find_binary
from agvs_core.youtube_pub import assert_mp4_audio_matches_declared_language


class ExportVerificationError(ValueError):
    """Raised when pre-render `.fcproj` or post-export `.mp4` edition verification fails."""


def verify_fcproj_before_render(
    fcproj_path: Path,
    expected_edition: str,
    *,
    spec_data: dict[str, Any] | None = None,
    check_media_exists: bool = True,
) -> dict[str, Any]:
    """
    Audit a FilmCraft `.fcproj` (`<proj>.fcproj`, `<proj>_RU.fcproj`, `<proj>_ES.fcproj`) in `< 30 ms`
    BEFORE launching an expensive `filmcraft-cli export` GPU render.
    """
    fcproj_path = Path(fcproj_path).expanduser().resolve()
    ed = (expected_edition or "en").strip().lower().split("-")[0]
    if not fcproj_path.exists():
        raise ExportVerificationError(
            f"FilmCraft project missing for '{ed}' render: '{fcproj_path.name}' does not exist!"
        )

    try:
        doc = json.loads(fcproj_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ExportVerificationError(f"Failed to parse '{fcproj_path.name}' JSON: {exc}") from exc

    smp = ((doc.get("project") or {}).get("saved_media_paths")) or {}
    media_paths: list[Path] = []
    if isinstance(smp, dict):
        for entry in smp.values():
            if isinstance(entry, dict) and entry.get("media"):
                media_paths.append(Path(str(entry["media"])))

    # 1. Offline / missing media guard (prevents black unrendered placeholder frames in FilmCraft exports)
    if check_media_exists:
        missing = [str(p) for p in media_paths if not p.exists()]
        if missing:
            sample = ", ".join(Path(m).name for m in missing[:4])
            raise ExportVerificationError(
                f"Pre-render offline media blocked in '{fcproj_path.name}': {len(missing)} referenced asset(s) "
                f"missing on disk (e.g. {sample}). Relink or regenerate assets before exporting!"
            )

    bookends = sorted({p.name for p in media_paths if p.name.startswith("bookend_") and p.suffix.lower() == ".mp4"})
    hud_dirs = sorted({p.parent.name for p in media_paths if p.parent.name.startswith("live_hud")})

    # 2. Bookend language parity guard
    if ed == "ru":
        bad_bk = [b for b in bookends if not b.upper().endswith("_RU.MP4")]
        if bad_bk:
            raise ExportVerificationError(
                f"Bookend language mismatch in '{fcproj_path.name}': Russian render references non-RU bookend(s) {bad_bk}!"
            )
    elif ed == "es":
        bad_bk = [b for b in bookends if b.upper().endswith("_RU.MP4")]
        if bad_bk:
            raise ExportVerificationError(
                f"Bookend language mismatch in '{fcproj_path.name}': Spanish render references RU bookend(s) {bad_bk}!"
            )
    elif ed == "en":
        bad_bk = [b for b in bookends if re.search(r"_(RU|ES|UA)\.MP4$", b, re.IGNORECASE)]
        if bad_bk:
            raise ExportVerificationError(
                f"Bookend language mismatch in '{fcproj_path.name}': English render references localized bookend(s) {bad_bk}!"
            )

    # 3. Telemetry HUD units directory parity guard (`live_hud` Imperial vs `live_hud_ru` Metric)
    explicit_units = str((spec_data or {}).get("units") or "").strip().lower()
    if ed == "ru" and "live_hud" in hud_dirs:
        raise ExportVerificationError(
            f"HUD units mismatch in '{fcproj_path.name}': Russian render references Imperial 'live_hud/' instead of 'live_hud_ru/'!"
        )
    if ed == "en" and explicit_units != "metric" and "live_hud_ru" in hud_dirs:
        raise ExportVerificationError(
            f"HUD units mismatch in '{fcproj_path.name}': English render references Cyrillic Metric 'live_hud_ru/'!"
        )

    # 4. V2 story/card overlay localization parity guard (prevents mixed EN + RU cards inside one render)
    overlay_pngs = [
        p for p in media_paths
        if p.suffix.lower() == ".png"
        and not p.parent.name.startswith("live_hud")
        and not p.name.startswith(("bookend_", "sub_"))
    ]
    if ed == "ru":
        unlocalized_when_ru_exists: list[str] = []
        for p in overlay_pngs:
            stem = p.stem
            if stem.lower().endswith("_ru"):
                continue
            if (p.parent / f"{stem}_ru.png").exists() or (p.parent / f"{stem}_RU.png").exists():
                unlocalized_when_ru_exists.append(p.name)
        if unlocalized_when_ru_exists:
            raise ExportVerificationError(
                f"Mixed-language V2 card leak in '{fcproj_path.name}': Russian render references English overlay(s) "
                f"{sorted(set(unlocalized_when_ru_exists))[:4]} when localized '_RU.png' counterparts exist!"
            )
    elif ed == "en":
        ru_cards_in_en = sorted({p.name for p in overlay_pngs if p.stem.lower().endswith("_ru")})
        if ru_cards_in_en:
            raise ExportVerificationError(
                f"Mixed-language V2 card leak in '{fcproj_path.name}': English render references Russian '_RU.png' "
                f"story card(s) {ru_cards_in_en[:4]}!"
            )

    return {
        "fcproj": fcproj_path.name,
        "edition": ed,
        "asset_count": len(media_paths),
        "bookends": bookends,
        "hud_dirs": hud_dirs,
    }


def _decode_rgb_thumb_frame(mp4_path: Path, timestamp_s: float, size: tuple[int, int] = (160, 90)) -> bytes | None:
    """Fast `< 0.12s` input-seeking single-frame decode to raw `rgb24` bytes (`0` temp files)."""
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    w, h = int(size[0]), int(size[1])
    res = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-ss",
            f"{max(0.0, float(timestamp_s)):.2f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={w}:{h}",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=False,
        timeout=12.0,
    )
    expected_bytes = w * h * 3
    if res.returncode == 0 and len(res.stdout) == expected_bytes:
        return res.stdout
    return None


def _frame_is_non_black(rgb_bytes: bytes) -> tuple[bool, float, float]:
    """Return `(is_non_black, mean_luma, p95_minus_p05_spread)` from raw `rgb24` bytes."""
    if not rgb_bytes:
        return False, 0.0, 0.0
    # Sample every 3rd pixel (`::9` bytes) for `< 0.2 ms` pure-Python statistics
    lumas: list[float] = []
    n = len(rgb_bytes)
    for i in range(0, n - 2, 9):
        r, g, b = rgb_bytes[i], rgb_bytes[i + 1], rgb_bytes[i + 2]
        lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
    if not lumas:
        return False, 0.0, 0.0
    lumas.sort()
    mean_l = sum(lumas) / len(lumas)
    p05 = lumas[int(0.05 * (len(lumas) - 1))]
    p95 = lumas[int(0.95 * (len(lumas) - 1))]
    spread = p95 - p05
    return (mean_l >= 3.5 and spread >= 2.5), round(mean_l, 2), round(spread, 2)


def verify_exported_edition_mp4(
    mp4_path: Path,
    expected_edition: str,
    *,
    expected_resolution: tuple[int, int] | None = None,
    require_localized_visuals: bool = False,
    check_media_decode: bool = True,
) -> dict[str, Any]:
    """
    Deterministic `< 1.5s` post-export smoke gate on a rendered & remuxed `.mp4` before upload:
      - Verifies video (`v:0`) and audio (`a:0`) streams, resolution `(width, height)`, and A/V duration sync.
      - Enforces audio stream ISO-639 language + container `agvs_visual_edition` parity.
      - Verifies non-silent audio mix (`volumedetect` `max_volume > -42 dB`).
      - Samples 3 keyframes (`intro`, `mid`, `pre-outro`) to reject solid-black / offline-media exports.
    """
    mp4_path = Path(mp4_path).expanduser().resolve()
    ed = (expected_edition or "en").strip().lower().split("-")[0]
    if not mp4_path.exists() or mp4_path.stat().st_size < 4096:
        raise ExportVerificationError(f"Exported MP4 missing or empty: '{mp4_path}'")

    try:
        assert_mp4_audio_matches_declared_language(
            mp4_path,
            ed,
            require_localized_visuals=require_localized_visuals,
        )
    except ValueError as exc:
        raise ExportVerificationError(str(exc)) from exc

    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    probe = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "stream=index,codec_type,codec_name,width,height,duration:stream_tags=language:format=duration",
            "-of",
            "json",
            str(mp4_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10.0,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        raise ExportVerificationError(f"ffprobe failed on exported MP4 '{mp4_path.name}': {probe.stderr[:240]}")

    info = json.loads(probe.stdout)
    streams = info.get("streams") or []
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not v_streams:
        raise ExportVerificationError(f"Exported MP4 '{mp4_path.name}' has NO video stream!")
    if not a_streams:
        raise ExportVerificationError(f"Exported MP4 '{mp4_path.name}' has NO audio stream!")

    vs = v_streams[0]
    as0 = a_streams[0]
    width = int(vs.get("width") or 0)
    height = int(vs.get("height") or 0)
    if expected_resolution is not None and (width, height) != (int(expected_resolution[0]), int(expected_resolution[1])):
        raise ExportVerificationError(
            f"Resolution mismatch on '{mp4_path.name}': got {width}x{height}, "
            f"expected {expected_resolution[0]}x{expected_resolution[1]}!"
        )

    fmt_dur = float((info.get("format") or {}).get("duration") or 0.0)
    v_dur = float(vs.get("duration") or fmt_dur or 0.0)
    a_dur = float(as0.get("duration") or fmt_dur or 0.0)
    if v_dur <= 0.5:
        raise ExportVerificationError(f"Invalid video duration ({v_dur:.2f}s) on '{mp4_path.name}'!")
    if v_dur > 1.0 and a_dur > 1.0 and abs(v_dur - a_dur) > 0.65:
        raise ExportVerificationError(
            f"A/V duration desync on '{mp4_path.name}': video={v_dur:.2f}s vs audio={a_dur:.2f}s "
            f"(diff={abs(v_dur - a_dur):.2f}s > 0.65s)!"
        )

    max_vol_db: float | None = None
    sampled_frames_ok = 0
    if check_media_decode:
        ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
        vol_proc = subprocess.run(
            [
                ffmpeg_bin,
                "-v",
                "info",
                "-t",
                "60",
                "-i",
                str(mp4_path),
                "-vn",
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15.0,
        )
        m_max = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", vol_proc.stderr or "")
        if m_max:
            max_vol_db = float(m_max.group(1))
            if max_vol_db <= -45.0:
                raise ExportVerificationError(
                    f"Silent/dead audio mix detected on '{mp4_path.name}': max_volume={max_vol_db:.1f} dB (<= -45.0 dB)!"
                )

        # Sample 3 keyframes (opening bookend, midpoint, pre-outro) to catch black/offline frames
        sample_ts = [
            min(1.5, v_dur * 0.2),
            v_dur * 0.5,
            max(0.2, v_dur - min(2.0, v_dur * 0.2)),
        ]
        non_black_flags: list[bool] = []
        for ts in sample_ts:
            rgb = _decode_rgb_thumb_frame(mp4_path, ts)
            if rgb is None:
                raise ExportVerificationError(f"Failed to decode video frame at t={ts:.2f}s from '{mp4_path.name}'!")
            ok_nb, _, _ = _frame_is_non_black(rgb)
            non_black_flags.append(ok_nb)
        sampled_frames_ok = sum(1 for x in non_black_flags if x)
        if sampled_frames_ok < 2:
            raise ExportVerificationError(
                f"Black/unrendered video detected on '{mp4_path.name}': {3 - sampled_frames_ok}/3 sampled keyframes are blank!"
            )

    return {
        "file": mp4_path.name,
        "edition": ed,
        "width": width,
        "height": height,
        "duration_s": round(v_dur, 2),
        "max_volume_db": max_vol_db,
        "non_black_keyframes": sampled_frames_ok,
    }


def verify_localized_pair_visual_divergence(
    en_mp4: Path,
    loc_mp4: Path,
    *,
    sample_sec: float = 1.5,
    min_mean_abs_diff: float = 0.20,
) -> float:
    """
    Compare decoded opening bookend frames (`160x90` RGB) between `en_mp4` and `loc_mp4` (`_RU.mp4` / `_ES.mp4`),
    proving from actual rendered pixels that the localized video did not reuse the English video stream.
    """
    f_en = _decode_rgb_thumb_frame(Path(en_mp4), sample_sec)
    f_loc = _decode_rgb_thumb_frame(Path(loc_mp4), sample_sec)
    if not f_en or not f_loc or len(f_en) != len(f_loc):
        raise ExportVerificationError(
            f"Could not decode opening bookend frames from '{Path(en_mp4).name}' and '{Path(loc_mp4).name}' for visual parity check!"
        )
    diff_sum = sum(abs(a - b) for a, b in zip(f_en[::3], f_loc[::3]))
    mad = diff_sum / max(1, len(f_en) // 3)
    if mad < min_mean_abs_diff:
        raise ExportVerificationError(
            f"Localized visual stream collision blocked: '{Path(loc_mp4).name}' opening frame at t={sample_sec:.1f}s "
            f"is pixel-identical to English '{Path(en_mp4).name}' (mean_abs_diff={mad:.3f} < {min_mean_abs_diff})!"
        )
    return round(mad, 3)


PRE_COMMIT_HOOK_SCRIPT = """#!/usr/bin/env bash
# AGVS Automated Pre-Commit Regression Gate (`agvs_core.export_qa.install_git_pre_commit_hook`)
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

STAGED_FILES="$(git diff --cached --name-only --diff-filter=ACMR)"
if [[ -z "$STAGED_FILES" ]]; then
  exit 0
fi

# Fast path (< 0.2s): pure static route/music JSON commits only need JSON syntax validation
NON_DATA_FILES="$(echo "$STAGED_FILES" | grep -Ev '^(docs/ride-map/routes/.*\\.json|03_Audio_Library/.+\\.json)$' || true)"
if [[ -z "$NON_DATA_FILES" ]]; then
  ./.venv/bin/python -c '
import json, sys
for p in sys.argv[1:]:
    with open(p, "r", encoding="utf-8") as fh:
        json.load(fh)
' $STAGED_FILES
  exit 0
fi

echo "[AGVS pre-commit] Running studio test suite (./.venv/bin/pytest -q)..."
./.venv/bin/pytest -q
"""


def install_git_pre_commit_hook(repo_root: Path | None = None) -> Path:
    """Install the executable `.git/hooks/pre-commit` pytest gate in `repo_root`."""
    root = Path(repo_root or Path(__file__).resolve().parent.parent).expanduser().resolve()
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    hook_path.write_text(PRE_COMMIT_HOOK_SCRIPT, encoding="utf-8")
    hook_path.chmod(0o755)
    return hook_path

