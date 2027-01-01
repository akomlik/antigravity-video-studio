from __future__ import annotations

import json
from pathlib import Path
import pytest

from agvs_core.flickr_pub import (
    compute_safe_flickr_1080p_bitrate_kbps,
    flickr_privacy_to_flags,
    is_project_audience_restricted,
    normalize_flickr_privacy,
    resolve_project_flickr_privacy,
    wait_for_flickr_video_ready_and_lock_perms,
)


def test_flickr_privacy_aliases_and_flags() -> None:
    assert normalize_flickr_privacy("Friends & Family") == "friends_family"
    assert normalize_flickr_privacy("friends-and-family") == "friends_family"
    assert normalize_flickr_privacy("restricted") == "friends_family"
    assert normalize_flickr_privacy("family") == "family"
    assert normalize_flickr_privacy("private") == "private"
    assert normalize_flickr_privacy("public") == "public"

    # Friends & Family MUST set is_public=False, is_friend=True, is_family=True, perm_comment=1, perm_addmeta=1
    assert flickr_privacy_to_flags("friends_family") == (False, True, True, 1, 1)
    assert flickr_privacy_to_flags("family") == (False, False, True, 1, 1)
    assert flickr_privacy_to_flags("private") == (False, False, False, 0, 0)
    assert flickr_privacy_to_flags("public") == (True, False, True, 3, 2)


def test_restricted_project_auto_resolves_to_friends_family_and_blocks_public_leak(tmp_path: Path) -> None:
    proj = tmp_path / "2026-12-15_Mexico_Dental_Trip"
    proj.mkdir()
    (proj / "youtube_metadata.json").write_text(
        json.dumps({"privacy_status": "unlisted", "playlists": ["Family", "2026 Palm Springs"]}),
        encoding="utf-8",
    )

    restricted, reason = is_project_audience_restricted(proj)
    assert restricted is True
    assert "family" in reason.lower()

    # Auto mode MUST resolve to friends_family at upload time (never public!)
    assert resolve_project_flickr_privacy(proj, "auto") == "friends_family"

    # Accidental `--privacy public` on a restricted project MUST be rejected before uploading a single byte!
    with pytest.raises(PermissionError, match="Refusing to upload restricted project"):
        resolve_project_flickr_privacy(proj, "public")

    # Explicit human-confirmed override works only when flag is set
    assert resolve_project_flickr_privacy(proj, "public", allow_public_on_restricted=True) == "public"


def test_storyboard_yaml_flickr_privacy_honored(tmp_path: Path) -> None:
    proj = tmp_path / "2026-12-20_Family_Dinner"
    proj.mkdir()
    (proj / "Storyboard.md").write_text(
        "# Storyboard\n\n```yaml\ndefault_privacy: unlisted\nflickr_privacy: friends_family\n```\n",
        encoding="utf-8",
    )
    assert resolve_project_flickr_privacy(proj, "auto") == "friends_family"
    with pytest.raises(PermissionError):
        resolve_project_flickr_privacy(proj, "public")


def test_routine_public_ride_defaults_to_public(tmp_path: Path) -> None:
    proj = tmp_path / "2026-12-18_Indian_Canyon"
    proj.mkdir()
    (proj / "youtube_metadata.json").write_text(
        json.dumps({"privacy_status": "unlisted", "playlists": ["2026 Palm Springs"]}),
        encoding="utf-8",
    )
    assert resolve_project_flickr_privacy(proj, "auto") == "public"


def test_duration_adaptive_1080p_bitrate_stays_under_1gb_for_20min_film() -> None:
    # 3-minute ride -> full 14,000 kbps ceiling
    assert compute_safe_flickr_1080p_bitrate_kbps(180.0) == 14_000
    # 20m24s (1224s) feature -> ~5,850 kbps so total file stays ~930 MB (< 1 GiB Flickr ceiling!)
    kbps_20m = compute_safe_flickr_1080p_bitrate_kbps(1224.0)
    assert 5_400 <= kbps_20m <= 6_100
    est_bytes = ((kbps_20m + 224) * 1000 / 8) * 1224.0
    assert est_bytes <= 940_000_000


def test_wait_for_flickr_video_ready_polls_until_transcode_done() -> None:
    calls: list[str] = []

    class FakeResp:
        def __init__(self, payload: dict):
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class FakeSession:
        def __init__(self) -> None:
            self.tick = 0

        def post(self, url: str, data: dict) -> FakeResp:
            calls.append(f"post:{data['method']}:{data['is_public']}:{data['is_friend']}:{data['is_family']}")
            if self.tick == 0:
                return FakeResp({"stat": "fail", "code": 106, "message": "still processing"})
            return FakeResp({"stat": "ok"})

        def get(self, url: str, params: dict) -> FakeResp:
            calls.append(f"get:{params['method']}")
            if params["method"] == "flickr.photos.getSizes":
                return FakeResp({"sizes": {"size": [{"label": "1080p", "media": "video"}]}})
            if self.tick == 0:
                self.tick += 1
                return FakeResp({"photo": {"video": {"ready": 0, "pending": 1, "failed": 0}}})
            return FakeResp({"photo": {"video": {"ready": 1, "pending": 0, "failed": 0}}})

    state = wait_for_flickr_video_ready_and_lock_perms(
        FakeSession(),
        "55719636489",
        privacy="friends_family",
        timeout_s=5.0,
        poll_interval_s=0.01,
    )
    assert state["is_playable"] is True
    assert state["playable_streams"] == 1
    assert "post:flickr.photos.setPerms:0:1:1" in calls
    assert len(calls) == 5


def test_upload_payload_uses_content_type_1_video_not_3_animation_cgi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import requests
    import agvs_core.flickr_pub as fp

    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"\x00" * 1024)

    captured_data: dict = {}

    class FakeHttpResp:
        status_code = 200
        text = "<rsp stat='ok'><photoid>12345</photoid></rsp>"

    def fake_post(url: str, data: dict, files: dict, headers: dict, timeout: tuple) -> FakeHttpResp:
        captured_data.update(data)
        return FakeHttpResp()

    monkeypatch.setattr(fp, "get_flickr_credentials", lambda: ("k", "s", "t", "ts"))
    monkeypatch.setattr(requests, "post", fake_post)

    pid = fp.upload_video_to_flickr(
        session=None,
        video_path=vid,
        title="2026-12-15 · Trip",
        description="Clean human description",
        tags="video",
        is_public=False,
        is_friend=True,
        is_family=True,
    )
    assert pid == "12345"
    # Flickr upload API: content_type=1 -> Photo/Video (live-action); 3 -> Other/Animation/CGI!
    assert captured_data["content_type"] == "1"
    assert captured_data["is_public"] == "0"
    assert captured_data["is_friend"] == "1"
    assert captured_data["is_family"] == "1"


def test_flickr_4k_rate_cap_preserves_native_4k_up_to_6m30s_and_downscales_longer_films(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import agvs_core.flickr_pub as fp

    # 1. Pure planning across all 3 regimes:
    # 4m50s (289.9s) 4K landscape -> preserves native 3840x2160 (scale_vf is None) @ ~27 Mbps!
    plan_290 = fp.plan_flickr_size_cap_transcode(289.9, 3840, 2160)
    assert plan_290["preserve_4k"] is True
    assert plan_290["scale_vf"] is None
    assert 26_000 <= plan_290["target_kbps"] <= 28_000
    assert plan_290["suffix"] == "_4k_flickr.mp4"
    # Bounded < 1,015,000,000 bytes (< 968 MiB)
    assert ((plan_290["max_kbps"] + 320) * 1000 / 8) * 289.9 < 1_015_000_000

    # 6m30s (390.0s) 4K portrait (2160x3840) -> still >= 20.0 Mbps, preserves native 4K!
    plan_390 = fp.plan_flickr_size_cap_transcode(390.0, 2160, 3840)
    assert plan_390["preserve_4k"] is True
    assert plan_390["scale_vf"] is None
    assert plan_390["target_kbps"] >= 20_000

    # 8m12s (492.0s) 4K landscape -> < 20.0 Mbps (~15.8 Mbps), steps down to 1080p!
    plan_492 = fp.plan_flickr_size_cap_transcode(492.0, 3840, 2160)
    assert plan_492["preserve_4k"] is False
    assert plan_492["scale_vf"] == "scale=1920:1080"
    assert plan_492["suffix"] == "_1080p.mp4"

    # Long portrait 4K -> steps down to portrait 1080:1920 (never squished to 1920:1080!)
    plan_portrait_long = fp.plan_flickr_size_cap_transcode(520.0, 2160, 3840)
    assert plan_portrait_long["preserve_4k"] is False
    assert plan_portrait_long["scale_vf"] == "scale=1080:1920"

    # 2. Verify ffmpeg invocation in transcode_video_for_flickr_cap omits `-vf scale=...` on 4m50s 4K
    #    and falls back to 1080p ONLY if a 4K pass ever exceeded 1,040,000,000 bytes!
    src_mp4 = tmp_path / "master_4k.mp4"
    src_mp4.write_bytes(b"0" * 1024)
    ffmpeg_calls: list[list[str]] = []

    monkeypatch.setattr(fp, "_probe_video_duration_seconds", lambda p: 289.9)
    monkeypatch.setattr(fp, "_probe_video_dimensions", lambda p: (3840, 2160))

    def fake_run_ok(cmd: list[str], check: bool = True) -> None:
        ffmpeg_calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"x" * 500_000)

    monkeypatch.setattr(fp.subprocess, "run", fake_run_ok)
    out_4k = fp.transcode_video_for_flickr_cap(src_mp4)
    assert out_4k.name == "master_4k_4k_flickr.mp4"
    assert len(ffmpeg_calls) == 1
    assert "-vf" not in ffmpeg_calls[0]

    # Simulate pathological VBR overshoot (> 1,040,000,000 B) -> automatic 1080p safety fallback
    ffmpeg_calls.clear()

    class OversizeStat:
        st_size = 1_055_000_000

    orig_stat = Path.stat

    def fake_stat(self: Path, *args, **kwargs):
        if self.name == "master_4k_4k_flickr.mp4":
            return OversizeStat()
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    out_fb = fp.transcode_video_for_flickr_cap(src_mp4)
    assert out_fb.name == "master_4k_1080p.mp4"
    assert len(ffmpeg_calls) == 2
    assert "-vf" in ffmpeg_calls[1]
    assert "scale=1920:1080" in ffmpeg_calls[1]


def test_flickr_curl_upload_handles_comma_in_filename_without_curl_26(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression test for `2026-12-28_Day8,9_Ride_Routine_1080p.mp4` (`curl: (26)` comma separator bug)."""
    import http.server
    import subprocess
    import threading
    import agvs_core.flickr_pub as fp

    comma_dir = tmp_path / "2026-12-28_Day8,9_Ride_Routine"
    comma_dir.mkdir(parents=True)
    comma_mp4 = comma_dir / "2026-12-28_Day8,9_Ride_Routine_1080p.mp4"
    payload = b"FAKE_MP4_PAYLOAD_WITH_COMMA_PATH" * 64
    comma_mp4.write_bytes(payload)

    received_bodies: list[bytes] = []

    class UploadHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            received_bodies.append(self.rfile.read(length))
            resp = b"<rsp stat='ok'><photoid>987654321</photoid></rsp>"
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, format: str, *args) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), UploadHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Execute real /usr/bin/curl via _stage_curl_safe_upload_link against local HTTP server
        curl_bin = "/usr/bin/curl" if Path("/usr/bin/curl").exists() else fp.find_binary("curl")
        assert curl_bin is not None
        staging = tmp_path / "staging"
        staging.mkdir()
        resp_xml = staging / "resp.xml"
        safe_link, safe_filename = fp._stage_curl_safe_upload_link(comma_mp4, staging)
        assert "," not in str(safe_link)
        assert "," not in safe_filename

        proc = subprocess.run(
            [
                str(curl_bin),
                "--http1.1",
                "-sS",
                "-o", str(resp_xml),
                "--form-string", "title=2026-12-28 Ride Routine",
                "-F", f"photo=@{safe_link};filename={safe_filename};type=video/mp4",
                f"http://127.0.0.1:{port}/services/upload/",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"curl failed with rc={proc.returncode}: {proc.stderr}"
        assert "<photoid>987654321</photoid>" in resp_xml.read_text(encoding="utf-8")
        assert len(received_bodies) == 1
        assert payload in received_bodies[0]
    finally:
        server.shutdown()
        server.server_close()

