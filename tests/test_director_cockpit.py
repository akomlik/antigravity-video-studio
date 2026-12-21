from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from agvs_core.director_cockpit import CockpitSpec, build_director_cockpit_html, main as cockpit_main
from agvs_core.photo_restore import generate_vintage_story_illustration


def test_build_director_cockpit_html_bundles_audio_video_and_stills(tmp_path: Path) -> None:
    raw_dir = tmp_path / "2026-12-21_Test_Ride"
    raw_dir.mkdir(parents=True)

    # 1. Synthetic still photo
    still_path = raw_dir / "hero_still.jpg"
    Image.new("RGB", (640, 360), (45, 110, 180)).save(still_path, quality=85)

    # 2. Synthetic 2.5s video + sine audio clip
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

    # 3. Synthetic 5s music track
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
        "project_name": "2026-12-21_Test_Ride",
        "title": "Test Ride — Side-Panel Cockpit",
        "controlling_idea": "Testing 1-click multimedia selection",
        "raw_dir": str(raw_dir),
        "settings": {
            "primary_language": "en",
            "publishing_mode": "option_a",
            "youtube_public_policy": "suspend_reserve",
            "youtube_queue_priority": "high_front",
            "flickr_privacy": "friends_family",
            "hud_mode": "auto",
            "archival_treatment": "memory_dissolve",
            "execution_flow": "pause_for_filmcraft_review",
        },
        "music_candidates": [
            {
                "id": "m1",
                "file": str(song_path),
                "title": "Test Groove",
                "artist": "Epidemic Sound",
                "meta": "118 BPM",
                "hook_start_s": 0.5,
                "hook_dur_s": 3.5,
                "selected": True,
            }
        ],
        "stills": [
            {
                "id": "st1",
                "file": "hero_still.jpg",
                "title": "Summit Still",
                "caption": "Curated photo",
                "kind": "image",
                "selected": True,
            }
        ],
        "scenes": [
            {
                "id": "TL-01",
                "title": "Opening rollout",
                "refs": "#01–#03 · clip_01.mp4",
                "preview_src": "clip_01.mp4",
                "preview_start_s": 0.0,
                "preview_dur_s": 2.0,
                "rotation_deg": 180.0,
                "short": {"s": 12, "desc": "12s tight hook"},
                "medium": {"s": 24, "desc": "24s balanced opening"},
                "full": {"s": 36, "desc": "36s full rollout"},
                "default_tier": "medium",
            }
        ],
    }

    spec_path = tmp_path / "cockpit_spec.json"
    spec_path.write_text(json.dumps(spec_data), encoding="utf-8")
    html_out = tmp_path / "artifact_cockpit.html"

    rc = cockpit_main(["--spec", str(spec_path), "--html-out", str(html_out)])
    assert rc == 0
    assert html_out.exists()
    html_text = html_out.read_text(encoding="utf-8")
    assert "https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js" in html_text
    assert '"m1":"' in html_text
    assert '"st1":"' in html_text
    assert '"TL-01":"' in html_text
    assert "/*__MEDIA_PACK__*/" not in html_text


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
