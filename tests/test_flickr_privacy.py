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
