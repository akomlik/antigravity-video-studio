"""
agvs_core/multicam_lab.py
4K Multi-Camera & Multi-Mic Split-Screen Lab Reel Generator (Article XIX).

Builds frame-locked (10 ms audio envelope cross-correlated) 4K UHD (3840x2160 @ 30fps)
split-screen, animated-wipe, and 250% pixel-peeper comparison reels with live A/B/C
audio switching and real-time oscilloscope waveforms across:
  - BleeqUP Rover AI Glasses (2.7K 2880x1620, open-temple wind-filtered mics)
  - DJI Osmo Action 5 Pro (4K 3840x2160 10-bit, wireless DJI Mic Mini + raw .WAV body mic)
  - iPhone 15 Pro (4K 3840x2160 handheld Smart HDR)
"""

from __future__ import annotations

import argparse
import array
import math
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw

from agvs_core.config import find_binary, get_exports_dir, get_hot_media_dir
from agvs_core.vintage_cards import (
    DEFAULT_SPLIT_LEFT_LABEL,
    DEFAULT_SPLIT_RIGHT_LABEL,
    load_apple_font,
    render_split_screen_labels_png,
)


def correlate_audio_offset_s(
    long_media: Path,
    long_start_s: float,
    long_dur_s: float,
    short_media: Path,
    short_start_s: float,
    short_dur_s: float,
    sr: int = 4000,
) -> tuple[float, float]:
    """Return `(matched_long_time_s, correlation)` at 10 ms resolution using stdlib audio envelopes."""
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"

    def _env(path: Path, ss: float, dur: float) -> list[float]:
        with tempfile.NamedTemporaryFile(suffix=".wav") as tf:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-ss",
                    f"{ss:.3f}",
                    "-t",
                    f"{dur:.3f}",
                    "-i",
                    str(path),
                    "-ac",
                    "1",
                    "-ar",
                    str(sr),
                    tf.name,
                    "-loglevel",
                    "error",
                ],
                check=True,
            )
            with wave.open(tf.name, "rb") as wf:
                pcm = array.array("h", wf.readframes(wf.getnframes()))
        step = max(1, sr // 100)  # 100 Hz (10 ms)
        n = len(pcm) // step
        vals = [sum(abs(pcm[i * step + k]) for k in range(step)) / step for i in range(n)]
        mean_v = sum(vals) / max(1, len(vals))
        std_v = math.sqrt(sum((x - mean_v) ** 2 for x in vals) / max(1, len(vals))) + 1e-6
        return [(x - mean_v) / std_v for x in vals]

    e_long = _env(long_media, long_start_s, long_dur_s)
    e_short = _env(short_media, short_start_s, short_dur_s)
    len_l, len_s = len(e_long), len(e_short)
    best_idx, best_corr = 0, -1e9
    for i in range(max(1, len_l - len_s + 1)):
        c = sum(e_long[i + k] * e_short[k] for k in range(0, len_s, 2)) / max(1, len_s // 2)
        if c > best_corr:
            best_corr = c
            best_idx = i
    return round(long_start_s + best_idx / 100.0, 3), round(best_corr, 3)


def render_lab_overlay_png(
    out_png: Path,
    *,
    exp_tag: str,
    exp_title: str,
    left_cam: str,
    left_spec: str,
    right_cam: str,
    right_spec: str,
    active_audio_side: str,  # "left" | "right" | "body_wav" | "both_wipe"
    active_audio_label: str,
    bottom_note: str,
    draw_center_divider: bool = True,
    left_corner_label: str | None = None,
    right_corner_label: str | None = None,
) -> Path:
    """Render a 3840x2160 RGBA broadcast HUD overlay for a split-screen lab phase."""
    w, h = 3840, 2160
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Top title banner
    d.rounded_rectangle([60, 36, 3780, 154], radius=22, fill=(18, 22, 28, 218), outline=(216, 207, 192, 180), width=3)
    f_tag = load_apple_font("stamp_mono", 32, text=exp_tag)
    f_title = load_apple_font("hero_title", 44, text=exp_title)
    tb = d.textbbox((0, 0), exp_tag, font=f_tag)
    pill_w = max(460, (tb[2] - tb[0]) + 64)
    d.rounded_rectangle([88, 58, 88 + pill_w, 132], radius=14, fill=(184, 58, 42, 245))
    d.text((88 + (pill_w - (tb[2] - tb[0])) // 2, 75), exp_tag, font=f_tag, fill=(252, 249, 242, 255))
    d.text((88 + pill_w + 36, 69), exp_title, font=f_title, fill=(252, 249, 242, 255))

    # Center split line & active border highlight
    if draw_center_divider:
        d.line([(1920, 160), (1920, 1920)], fill=(252, 249, 242, 215), width=6)

    emerald = (46, 204, 113, 245)
    amber = (243, 156, 18, 245)
    crimson = (231, 76, 60, 245)
    slate = (30, 35, 44, 212)

    left_active = active_audio_side == "left"
    right_active = active_audio_side == "right"
    wav_active = active_audio_side == "body_wav"

    # Left camera badge
    l_outline = emerald if left_active else (216, 207, 192, 150)
    d.rounded_rectangle([68, 184, 1560, 326], radius=18, fill=slate, outline=l_outline, width=5 if left_active else 2)
    f_cam = load_apple_font("body_bold", 42, text=left_cam + right_cam)
    f_spec = load_apple_font("stamp_mono", 30, text=left_spec + right_spec)
    d.text((100, 202), left_cam, font=f_cam, fill=emerald if left_active else (252, 249, 242, 255))
    d.text((100, 264), left_spec, font=f_spec, fill=(212, 218, 226, 240))

    # Right camera badge (left-aligned inside right panel `[1988..3480]` to match per-panel corner geometry)
    r_outline = crimson if wav_active else (emerald if right_active else (216, 207, 192, 150))
    d.rounded_rectangle([1988, 184, 3480, 326], radius=18, fill=slate, outline=r_outline, width=5 if (right_active or wav_active) else 2)
    d.text(
        (2020, 202),
        right_cam,
        font=f_cam,
        fill=crimson if wav_active else (emerald if right_active else (252, 249, 242, 255)),
    )
    d.text((2020, 264), right_spec, font=f_spec, fill=(212, 218, 226, 240))

    # Crisp per-panel corner labels (QA #10 / #11: e.g. `HB · LOCKED` vs `WIDE · LEAN`)
    eff_left_lbl = left_corner_label
    eff_right_lbl = right_corner_label
    if draw_center_divider and eff_left_lbl is None and eff_right_lbl is None:
        eff_left_lbl = left_cam.split("(")[0].strip()[:22] or DEFAULT_SPLIT_LEFT_LABEL
        eff_right_lbl = right_cam.split("(")[0].strip()[:22] or DEFAULT_SPLIT_RIGHT_LABEL

    if eff_left_lbl or eff_right_lbl:
        lbl_im = render_split_screen_labels_png(
            None,
            left_label=eff_left_lbl or DEFAULT_SPLIT_LEFT_LABEL,
            right_label=eff_right_lbl or DEFAULT_SPLIT_RIGHT_LABEL,
            y_offset=348,
        )
        if isinstance(lbl_im, Image.Image):
            img = Image.alpha_composite(img, lbl_im.convert("RGBA"))
        d = ImageDraw.Draw(img)

    # Bottom audio switcher & oscilloscope frame
    pill_color = crimson if wav_active else (emerald if (left_active or right_active) else amber)
    d.rounded_rectangle([420, 1850, 3420, 2110], radius=24, fill=(16, 20, 26, 228), outline=pill_color, width=5)
    f_aud = load_apple_font("body_bold", 42, text=active_audio_label)
    f_note = load_apple_font("body_bold", 32, text=bottom_note)
    d.text((468, 1874), active_audio_label, font=f_aud, fill=pill_color)
    d.text((468, 1934), bottom_note, font=f_note, fill=(242, 236, 225, 245))

    # Right-side oscilloscope viewport label `[2480..3380, 1875..2085]`
    d.rounded_rectangle([2500, 1874, 3384, 2086], radius=16, fill=(8, 12, 16, 235), outline=(95, 110, 130, 180), width=2)
    f_wave = load_apple_font("stamp_mono", 24, text="LIVE WAVEFORM")
    d.text((2524, 1884), "LIVE AUDIO WAVEFORM (48 kHz)", font=f_wave, fill=(160, 178, 196, 220))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def _encode_split_subsegment(
    ffmpeg_bin: str,
    out_mp4: Path,
    *,
    left_video: Path,
    left_ss: float,
    right_video: Path,
    right_ss: float,
    audio_source: Path,
    audio_ss: float,
    dur_s: float,
    overlay_png: Path,
    mode: str = "split_50_50",  # "split_50_50" | "zoom_250_loupe" | "sliding_wipe"
    left_crop_x: int = 960,
    right_crop_x: int = 960,
    audio_gain_db: float = 0.0,
    wave_hex: str = "0x2ECC71",
) -> Path:
    """Render one frame-locked 4K 30fps comparison sub-segment with live oscilloscope waveform."""
    if mode == "zoom_250_loupe":
        # 250% center detail crop on both cameras side-by-side
        vid_chain = (
            f"[0:v]fps=30,scale=4800:2700,crop=1920:2160:1440:270,setsar=1[lv];"
            f"[1:v]fps=30,scale=4800:2700,crop=1920:2160:1440:270,setsar=1[rv];"
            f"[lv][rv]hstack=inputs=2[vbase];"
        )
    elif mode == "sliding_wipe":
        # Full 3840x2160 frame of both cameras with animated vertical wipe sweeping left <-> right
        vid_chain = (
            f"[0:v]fps=30,scale=3840:2160,setsar=1,format=rgba[lv];"
            f"[1:v]fps=30,scale=3840:2160,setsar=1,format=rgba[rv];"
            f"[lv][rv]blend=all_expr='if(lt(X, 1920+1450*sin(2*PI*T/{dur_s:.2f})), A, B)'[vwipe];"
            f"color=c=white@0.92:s=8x1690:r=30:d={dur_s:.3f}[wbar];"
            f"[vwipe][wbar]overlay=x='1920+1450*sin(2*PI*t/{dur_s:.2f})-4':y=160[vbase];"
        )
    else:
        # Clean 1920x2160 50/50 split screen (preserving natural horizontal perspective)
        vid_chain = (
            f"[0:v]fps=30,scale=3840:2160,crop=1920:2160:{left_crop_x}:0,setsar=1[lv];"
            f"[1:v]fps=30,scale=3840:2160,crop=1920:2160:{right_crop_x}:0,setsar=1[rv];"
            f"[lv][rv]hstack=inputs=2[vbase];"
        )

    af_chain = (
        f"[2:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"volume={audio_gain_db:.1f}dB,"
        f"afade=t=in:st=0:d=0.12,afade=t=out:st={max(0.0, dur_s - 0.15):.2f}:d=0.15,"
        f"asplit=2[aout][awave];"
        f"[awave]volume=12dB,showwaves=s=844x156:mode=cline:rate=30:colors={wave_hex}[wavev];"
        f"[vbase][3:v]overlay=0:0:format=auto[vhud];"
        f"[vhud][wavev]overlay=2520:1918:format=auto,format=yuv420p[vout]"
    )

    cmd = [
        ffmpeg_bin,
        "-y",
        "-ss",
        f"{left_ss:.3f}",
        "-t",
        f"{dur_s:.3f}",
        "-i",
        str(left_video),
        "-ss",
        f"{right_ss:.3f}",
        "-t",
        f"{dur_s:.3f}",
        "-i",
        str(right_video),
        "-ss",
        f"{audio_ss:.3f}",
        "-t",
        f"{dur_s:.3f}",
        "-i",
        str(audio_source),
        "-framerate",
        "30",
        "-loop",
        "1",
        "-t",
        f"{dur_s:.3f}",
        "-i",
        str(overlay_png),
        "-filter_complex",
        vid_chain + af_chain,
        "-map",
        "[vout]",
        "-map",
        "[aout]",
        "-c:v",
        "h264_videotoolbox",
        "-b:v",
        "42M",
        "-r",
        "30",
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        str(out_mp4),
        "-loglevel",
        "error",
    ]
    subprocess.run(cmd, check=True)
    return out_mp4


def build_hwy74_multicam_lab_reel(
    raw_dir: Path,
    output_mp4: Path,
) -> dict[str, object]:
    """Build the 5-experiment 4K Split-Screen Camera & Audio Lab Reel for 2026-12-03_HWY_74_Climb."""
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    raw_dir = raw_dir.expanduser().resolve()
    output_mp4 = output_mp4.expanduser().resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    rov_descent = raw_dir / "VIDEO_1796333818175.MP4"
    dji_descent = raw_dir / "DJI_20261203133653_0011_D.MP4"
    wav_descent = raw_dir / "DJI_20261203133653_0011_D.WAV"

    iph_cvlink = raw_dir / "IMG_9489.MOV"
    dji_cvlink = raw_dir / "DJI_20261203143224_0021_D.MP4"

    rov_arrival = raw_dir / "VIDEO_1796339207372.MP4"
    dji_arrival = raw_dir / "DJI_20261203150616_0023_D.MP4"
    wav_arrival = raw_dir / "DJI_20261203150616_0023_D.WAV"

    # Measure exact 10 ms sample-correlated sync offsets
    off_descent_s, corr_descent = correlate_audio_offset_s(dji_descent, 0.0, 32.0, rov_descent, 0.0, 18.0)
    off_cvlink_s, corr_cvlink = correlate_audio_offset_s(dji_cvlink, 60.0, 48.0, iph_cvlink, 0.0, 21.0)
    off_arrival_s, corr_arrival = correlate_audio_offset_s(dji_arrival, 20.0, 185.0, rov_arrival, 0.0, 160.0)

    segments_spec = [
        # --- EXP 01: 30.5 MPH DESCENT — 3-WAY AUDIO SWITCH ---
        {
            "id": "01a_descent_mic_mini",
            "exp_tag": "LAB 01 / 05 · 30.5 MPH",
            "exp_title": "HIGH-SPEED DESCENT (HWY 74) — 3-MIC WIND & VOICE SHOOTOUT",
            "left_cam": "BLEEQUP ROVER AI (LEFT)",
            "left_spec": "2.7K 2880×1620 · 26 Mbps 8-bit · Eye-Level 5.5 ft",
            "right_cam": "DJI OSMO ACTION 5 PRO (RIGHT)",
            "right_spec": "4K 3840×2160 · 92 Mbps 10-bit · 83mm Blendr 3.2 ft",
            "active_side": "right",
            "active_label": "AUDIO A/C -> DJI MIC MINI (WIRELESS LAPEL · -18.7 dB MEAN)",
            "note": "Clean chest-clipped voice at 30.5 mph (49 km/h) · Zero wind clipping (-2.5 dBFS peak)",
            "left_v": rov_descent,
            "left_ss": 0.5,
            "right_v": dji_descent,
            "right_ss": off_descent_s + 0.5,
            "aud": dji_descent,
            "aud_ss": off_descent_s + 0.5,
            "dur": 5.0,
            "mode": "split_50_50",
            "gain_db": 3.0,
            "wave_hex": "0x2ECC71",
        },
        {
            "id": "01b_descent_rover_mic",
            "exp_tag": "LAB 01 / 05 · 30.5 MPH",
            "exp_title": "HIGH-SPEED DESCENT (HWY 74) — 3-MIC WIND & VOICE SHOOTOUT",
            "left_cam": "BLEEQUP ROVER AI (LEFT)",
            "left_spec": "2.7K 2880×1620 · 26 Mbps 8-bit · Eye-Level 5.5 ft",
            "right_cam": "DJI OSMO ACTION 5 PRO (RIGHT)",
            "right_spec": "4K 3840×2160 · 92 Mbps 10-bit · 83mm Blendr 3.2 ft",
            "active_side": "left",
            "active_label": "AUDIO B/C -> BLEEQUP ROVER TEMPLE MICS (-24.5 dB MEAN)",
            "note": "Same sentence 1s later on open-temple glasses mics · Unclipped (-12.7 dBFS) with wind rush",
            "left_v": rov_descent,
            "left_ss": 5.5,
            "right_v": dji_descent,
            "right_ss": off_descent_s + 5.5,
            "aud": rov_descent,
            "aud_ss": 5.5,
            "dur": 5.0,
            "mode": "split_50_50",
            "gain_db": 5.0,
            "wave_hex": "0x2ECC71",
        },
        {
            "id": "01c_descent_body_wav",
            "exp_tag": "LAB 01 / 05 · 30.5 MPH",
            "exp_title": "HIGH-SPEED DESCENT (HWY 74) — 3-MIC WIND & VOICE SHOOTOUT",
            "left_cam": "BLEEQUP ROVER AI (LEFT)",
            "left_spec": "2.7K 2880×1620 · 26 Mbps 8-bit · Eye-Level 5.5 ft",
            "right_cam": "ACTION 5 PRO INTERNAL .WAV",
            "right_spec": "Raw Camera-Body Backup Mic · 0.0 dBFS Clipped Wind!",
            "active_side": "body_wav",
            "active_label": "AUDIO C/C -> ACTION 5 PRO RAW BODY .WAV (0.0 dBFS CLIP!)",
            "note": "Why wireless Mic Mini matters on 30 mph descents (attenuated -10 dB here to protect ears!)",
            "left_v": rov_descent,
            "left_ss": 10.5,
            "right_v": dji_descent,
            "right_ss": off_descent_s + 10.5,
            "aud": wav_descent,
            "aud_ss": off_descent_s + 10.5,
            "dur": 4.5,
            "mode": "split_50_50",
            "gain_db": -10.0,
            "wave_hex": "0xE74C3C",
        },
        # --- EXP 02: SLIDING WIPE + 250% PIXEL-PEEPER LOUPE ---
        {
            "id": "02a_sliding_wipe",
            "exp_tag": "LAB 02 / 05 · WIPE",
            "exp_title": "PERSPECTIVE PARALLAX & SKY DYNAMIC RANGE (SLIDING WIPE)",
            "left_cam": "LEFT OF LINE: BLEEQUP ROVER",
            "left_spec": "Eye-Level 5.5 ft · Warmer Shadow Cast · 8-bit Sky Roll-Off",
            "right_cam": "RIGHT OF LINE: DJI ACTION 5 PRO",
            "right_spec": "Handlebar 3.2 ft · Neutral Asphalt · 10-bit Cloud Detail",
            "active_side": "both_wipe",
            "active_label": "ANIMATED FULL-FRAME WIPE (AUDIO: DJI MIC MINI)",
            "note": "Notice 2.3 ft vertical camera-height parallax & cloud highlight retention at 30.5 mph",
            "left_v": rov_descent,
            "left_ss": 18.0,
            "right_v": dji_descent,
            "right_ss": off_descent_s + 18.0,
            "aud": dji_descent,
            "aud_ss": off_descent_s + 18.0,
            "dur": 6.0,
            "mode": "sliding_wipe",
            "gain_db": 2.0,
            "wave_hex": "0xF39C12",
            "divider": False,
        },
        {
            "id": "02b_loupe_250",
            "exp_tag": "LAB 02 / 05 · 250% ZOOM",
            "exp_title": "250% PIXEL-PEEPER MAGNIFICATION (26 Mbps 2.7K vs 92 Mbps 4K)",
            "left_cam": "ROVER · 250% CENTER CROP",
            "left_spec": "2880×1620 Upscaled · Softer Distant Palms & Asphalt Grain",
            "right_cam": "DJI ACTION 5 PRO · 250% CROP",
            "right_spec": "3840×2160 Native 4K · Crisp Road Cracks, Signs & Fronds",
            "active_side": "right",
            "active_label": "2.5x PIXEL-PEEPER LOUPE AT 30.5 MPH (AUDIO: DJI MIC MINI)",
            "note": "3.5x higher video bitrate (92 vs 26 Mbps) preserves fine desert asphalt & foliage texture",
            "left_v": rov_descent,
            "left_ss": 26.0,
            "right_v": dji_descent,
            "right_ss": off_descent_s + 26.0,
            "aud": dji_descent,
            "aud_ss": off_descent_s + 26.0,
            "dur": 6.0,
            "mode": "zoom_250_loupe",
            "gain_db": 2.0,
            "wave_hex": "0x2ECC71",
        },
        # --- EXP 03: CV LINK STORM CLOUDS — IPHONE 15 PRO vs DJI ACTION 5 PRO ---
        {
            "id": "03a_cvlink_iphone",
            "exp_tag": "LAB 03 / 05 · 4K HDR",
            "exp_title": "CV LINK STORM SKY — IPHONE 15 PRO vs DJI ACTION 5 PRO",
            "left_cam": "IPHONE 15 PRO (HANDHELD 4K)",
            "left_spec": "Apple Smart HDR · Tilts From Garmin Map Up to Storm Clouds",
            "right_cam": "DJI ACTION 5 PRO (HANDLEBAR 4K)",
            "right_spec": "Fixed 83mm Blendr · RockSteady Horizon on White Concrete",
            "active_side": "left",
            "active_label": "AUDIO A/B -> IPHONE 15 PRO MICROPHONE (-26.4 dB MEAN)",
            "note": "Synchronized to ±10 ms (corr=0.850): iPhone captures Garmin closeup while DJI holds the trail",
            "left_v": iph_cvlink,
            "left_ss": 9.5,
            "right_v": dji_cvlink,
            "right_ss": off_cvlink_s + 9.5,
            "aud": iph_cvlink,
            "aud_ss": 9.5,
            "dur": 6.0,
            "mode": "split_50_50",
            "gain_db": 6.0,
            "wave_hex": "0x2ECC71",
        },
        {
            "id": "03b_cvlink_dji",
            "exp_tag": "LAB 03 / 05 · 4K HDR",
            "exp_title": "CV LINK STORM SKY — IPHONE 15 PRO vs DJI ACTION 5 PRO",
            "left_cam": "IPHONE 15 PRO (HANDHELD 4K)",
            "left_spec": "Punchier Local Contrast in Brooding Slate Storm Clouds",
            "right_cam": "DJI ACTION 5 PRO (HANDLEBAR 4K)",
            "right_spec": "Smoother 10-bit Highlight Gradation Across Horizon",
            "active_side": "right",
            "active_label": "AUDIO B/B -> DJI MIC MINI WIRELESS LAPEL (-27.8 dB MEAN)",
            "note": "Mid-sentence switch on 'Look at that sky!' — comparing Apple vs DJI storm-cloud rendering",
            "left_v": iph_cvlink,
            "left_ss": 15.5,
            "right_v": dji_cvlink,
            "right_ss": off_cvlink_s + 15.5,
            "aud": dji_cvlink,
            "aud_ss": off_cvlink_s + 15.5,
            "dur": 6.0,
            "mode": "split_50_50",
            "gain_db": 8.0,
            "wave_hex": "0x2ECC71",
        },
        # --- EXP 04: 40.01 MI GARMIN SAVE & SYNCHRONIZED FINGER META-MOMENT ---
        {
            "id": "04_garmin_finger_sync",
            "exp_tag": "LAB 04 / 05 · GAZE vs MOUNT",
            "exp_title": "40.01-MI ARRIVAL — RIDER GAZE (GARMIN SAVE) vs FIXED COCKPIT",
            "left_cam": "BLEEQUP ROVER (RIDER GAZE)",
            "left_spec": "Follows Head Down to Garmin '40.01 mi' Save Button!",
            "right_cam": "DJI ACTION 5 PRO (FIXED MOUNT)",
            "right_spec": "Watches Casa de Oro Patio — Catching the Same Finger at 0:08!",
            "active_side": "left",
            "active_label": "FRAME-SYNC PROOF: WATCH YOUR HAND AT 48s CROSS BOTH CAMERAS!",
            "note": "Why Rover + DJI complement each other: Rover sees what you look at; DJI holds the wide scene",
            "left_v": rov_arrival,
            "left_ss": 11.0,
            "right_v": dji_arrival,
            "right_ss": off_arrival_s + 11.0,
            "aud": dji_arrival,
            "aud_ss": off_arrival_s + 11.0,
            "dur": 10.0,
            "mode": "split_50_50",
            "gain_db": 4.0,
            "wave_hex": "0x2ECC71",
        },
        # --- EXP 05: 2-PERSON BALCONY DIALOGUE WITH NINA (FRAMING + 3 MICS) ---
        {
            "id": "05a_nina_rover",
            "exp_tag": "LAB 05 / 05 · 2-PERSON",
            "exp_title": "BALCONY CONVERSATION WITH NINA — EYE CONTACT & 3-MIC BALANCE",
            "left_cam": "BLEEQUP ROVER (EYE CONTACT)",
            "left_spec": "Naturally Frames Nina's Face as You Turn Toward Her!",
            "right_cam": "DJI ACTION 5 PRO (ON BIKE)",
            "right_spec": "Still Pointed at Patio Chair & Screen Door Until Lifted",
            "active_side": "left",
            "active_label": "AUDIO 1/3 -> BLEEQUP ROVER TEMPLE MICS (FACING NINA)",
            "note": "Nina ('Борщ сделала!') 10 ft away sounds clear & natural because glasses mics face her!",
            "left_v": rov_arrival,
            "left_ss": 137.5,
            "left_crop_x": 1520,
            "right_v": dji_arrival,
            "right_ss": off_arrival_s + 137.5,
            "aud": rov_arrival,
            "aud_ss": 137.5,
            "dur": 6.0,
            "mode": "split_50_50",
            "gain_db": 5.0,
            "wave_hex": "0x2ECC71",
        },
        {
            "id": "05b_nina_mic_mini",
            "exp_tag": "LAB 05 / 05 · 2-PERSON",
            "exp_title": "BALCONY CONVERSATION WITH NINA — EYE CONTACT & 3-MIC BALANCE",
            "left_cam": "BLEEQUP ROVER (EYE CONTACT)",
            "left_spec": "Follows Nina Walking Inside Toward Kitchen",
            "right_cam": "DJI ACTION 5 PRO + MIC MINI",
            "right_spec": "Lapel Clipped to Alexander's Jersey (0.5 ft vs 10 ft)",
            "active_side": "right",
            "active_label": "AUDIO 2/3 -> DJI MIC MINI (JERSEY LAPEL)",
            "note": "Rich broadcast warmth on Alexander, while Nina 10 ft away is softer than on Rover",
            "left_v": rov_arrival,
            "left_ss": 143.5,
            "right_v": dji_arrival,
            "right_ss": off_arrival_s + 143.5,
            "aud": dji_arrival,
            "aud_ss": off_arrival_s + 143.5,
            "dur": 6.0,
            "mode": "split_50_50",
            "gain_db": 5.0,
            "wave_hex": "0x2ECC71",
        },
        {
            "id": "05c_nina_body_wav",
            "exp_tag": "LAB 05 / 05 · 2-PERSON",
            "exp_title": "BALCONY CONVERSATION WITH NINA — EYE CONTACT & 3-MIC BALANCE",
            "left_cam": "BLEEQUP ROVER (EYE CONTACT)",
            "left_spec": "Eye-Level Doorway Follow",
            "right_cam": "ACTION 5 PRO .WAV BACKUP MIC",
            "right_spec": "Zero Wind Indoors/Balcony -> Useful Omnidirectional Room Backup!",
            "active_side": "body_wav",
            "active_label": "AUDIO 3/3 -> ACTION 5 PRO .WAV BODY BACKUP MIC (0 MPH WIND)",
            "note": "Article XIX .WAV Law verified: terrible at 30 mph, surprisingly balanced for stopped 2-person chat!",
            "left_v": rov_arrival,
            "left_ss": 149.5,
            "right_v": dji_arrival,
            "right_ss": off_arrival_s + 149.5,
            "aud": wav_arrival,
            "aud_ss": off_arrival_s + 149.5,
            "dur": 6.0,
            "mode": "split_50_50",
            "gain_db": 5.0,
            "wave_hex": "0xF39C12",
        },
    ]

    with tempfile.TemporaryDirectory(prefix="agvs_multicam_lab_") as tmp_s:
        tmp = Path(tmp_s)
        part_files: list[Path] = []
        for seg in segments_spec:
            ov_png = tmp / f"ov_{seg['id']}.png"
            render_lab_overlay_png(
                ov_png,
                exp_tag=str(seg["exp_tag"]),
                exp_title=str(seg["exp_title"]),
                left_cam=str(seg["left_cam"]),
                left_spec=str(seg["left_spec"]),
                right_cam=str(seg["right_cam"]),
                right_spec=str(seg["right_spec"]),
                active_audio_side=str(seg["active_side"]),
                active_audio_label=str(seg["active_label"]),
                bottom_note=str(seg["note"]),
                draw_center_divider=bool(seg.get("divider", True)),
            )
            part_mp4 = tmp / f"seg_{seg['id']}.mp4"
            _encode_split_subsegment(
                ffmpeg_bin,
                part_mp4,
                left_video=Path(seg["left_v"]),
                left_ss=float(seg["left_ss"]),
                right_video=Path(seg["right_v"]),
                right_ss=float(seg["right_ss"]),
                audio_source=Path(seg["aud"]),
                audio_ss=float(seg["aud_ss"]),
                dur_s=float(seg["dur"]),
                overlay_png=ov_png,
                mode=str(seg["mode"]),
                left_crop_x=int(seg.get("left_crop_x", 960)),
                right_crop_x=int(seg.get("right_crop_x", 960)),
                audio_gain_db=float(seg["gain_db"]),
                wave_hex=str(seg["wave_hex"]),
            )
            part_files.append(part_mp4)

        concat_txt = tmp / "concat.txt"
        concat_txt.write_text("".join(f"file '{p}'\n" for p in part_files), encoding="utf-8")
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(output_mp4),
                "-loglevel",
                "error",
            ],
            check=True,
        )

    return {
        "output_mp4": str(output_mp4),
        "sync_offsets": {
            "descent_dji_0011_at_rover_0s": off_descent_s,
            "descent_corr": corr_descent,
            "cvlink_dji_0021_at_iphone_0s": off_cvlink_s,
            "cvlink_corr": corr_cvlink,
            "arrival_dji_0023_at_rover_0s": off_arrival_s,
            "arrival_corr": corr_arrival,
        },
        "segments_count": len(segments_spec),
        "total_duration_s": round(sum(float(s["dur"]) for s in segments_spec), 2),
    }


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build 4K Multi-Camera & Audio Split-Screen Lab Reel")
    p.add_argument("--raw-dir", default=str(get_hot_media_dir() / "2026" / "2026-12-03_HWY_74_Climb"))
    p.add_argument(
        "--output",
        default=str(get_exports_dir() / "2026" / "2026-12-03_HWY_74_Climb_Camera_Audio_Lab_4K.mp4"),
    )
    args = p.parse_args(argv)
    info = build_hwy74_multicam_lab_reel(Path(args.raw_dir), Path(args.output))
    print(f"Built 4K Camera & Audio Lab Reel: {info['output_mp4']} ({info['total_duration_s']}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
