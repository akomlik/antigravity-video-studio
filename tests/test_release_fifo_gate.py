"""Unit tests for the project-wide multi-chat locked FIFO release gate & singleton launchd manager."""

from __future__ import annotations

import datetime as dt
import json
import plistlib
from pathlib import Path

import pytest

from agvs_core.release_pacing import (
    CANONICAL_LAUNCHD_LABEL,
    LAUNCHD_INTERVAL_SECONDS,
    ReleaseCadenceChallengeError,
    check_public_release_cadence,
    detect_rogue_release_schedulers,
    enqueue_option_b_pair,
    enqueue_public_release,
    format_utc_iso,
    get_release_gate_doctor_report,
    install_singleton_launchd_daemon,
    load_public_release_ledger,
    load_release_queue,
    parse_utc_iso,
    remove_queued_release,
    run_due_release_queue,
    save_public_release_ledger,
    snap_to_local_daytime_window,
)

PST = dt.timezone(dt.timedelta(hours=-8), name="PST")


def test_snap_to_local_daytime_window_pst() -> None:
    # 03:15 PST (11:15 UTC) -> 07:30 PST same day (15:30 UTC)
    early = dt.datetime(2026, 12, 15, 11, 15, tzinfo=dt.timezone.utc)
    assert snap_to_local_daytime_window(early, local_tz=PST) == dt.datetime(2026, 12, 15, 15, 30, tzinfo=dt.timezone.utc)

    # 14:20 PST (22:20 UTC) -> unchanged
    midday = dt.datetime(2026, 12, 15, 22, 20, tzinfo=dt.timezone.utc)
    assert snap_to_local_daytime_window(midday, local_tz=PST) == midday

    # 20:05 PST Dec 14 (04:05 UTC Dec 15) -> 07:30 PST Dec 15 (15:30 UTC Dec 15)
    late = dt.datetime(2026, 12, 15, 4, 5, tzinfo=dt.timezone.utc)
    assert snap_to_local_daytime_window(late, local_tz=PST) == dt.datetime(2026, 12, 15, 15, 30, tzinfo=dt.timezone.utc)


def test_multi_chat_dual_lane_fifo_eliminates_blind_offset_collisions(tmp_path: Path) -> None:
    ledger_p = tmp_path / "ledger.json"
    queue_p = tmp_path / "queue.json"
    now = dt.datetime(2026, 12, 14, 18, 55, tzinfo=dt.timezone.utc)  # Dec 14 10:55 PST

    # Historical ledger mirroring real Dec 13-14 channel state
    save_public_release_ledger(
        [
            {
                "video_id": "M3pnbtli7C0",
                "project_name": "2026-12-06 Queen-vs-Abba",
                "lang": "en",
                "release_tier": "main_feature",
                "went_public_at_utc": "2026-12-13T15:59:26Z",
            },
            {
                "video_id": "-qa8BYfDWCM",
                "project_name": "2026-12-12_CV_Link_W_Nina",
                "lang": "ru",
                "release_tier": "main_feature",
                "went_public_at_utc": "2026-12-14T00:36:23Z",
            },
            {
                "video_id": "6BPqslcLkPI",
                "project_name": "2026-12-12_Ceviche_Dinner",
                "lang": "ru",
                "release_tier": "main_feature",
                "went_public_at_utc": "2026-12-14T00:36:24Z",
            },
        ],
        ledger_path=ledger_p,
    )

    # Chat A queues CV_Link_W_Nina [EN] ("auto"), Chat B ALSO passes "+18h" on Ceviche_Dinner [EN]
    e1 = enqueue_public_release(
        delay_or_iso="auto",
        video_id="jx5A2EfDPsQ",
        project_name="2026-12-12_CV_Link_W_Nina",
        lang="en",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    e2 = enqueue_public_release(
        delay_or_iso="+18h",
        video_id="iwGDvMkWehg",
        project_name="2026-12-12_Ceviche_Dinner",
        lang="en",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )

    t1 = parse_utc_iso(e1["publish_after_utc"])
    t2 = parse_utc_iso(e2["publish_after_utc"])
    # e1 must wait >= 84h (3.5 days) after M3pnbtli7C0 (2026-12-13T15:59:26Z + 84h01m = 2026-12-17T04:00:26Z = Dec 16 20:00:26 PST -> snaps to Dec 17 07:30 PST)
    assert t1 == dt.datetime(2026, 12, 17, 15, 30, tzinfo=dt.timezone.utc)
    # e2 cannot collide with e1 even though Chat B asked for "+18h"; it advances >= 84h after e1 inside daytime window!
    assert (t2 - t1).total_seconds() >= 84.0 * 3600.0
    for ts in (t1, t2):
        loc_hm = (ts.astimezone(PST).hour, ts.astimezone(PST).minute)
        assert (7, 30) <= loc_hm <= (20, 0)

    # Chat C queues a brand-new Option B pair (EN + RU) -> EN takes FIFO #3, RU staggers >= 18h after its EN!
    opt_b_meta = tmp_path / "opt_b_meta.json"
    opt_b_meta.write_text(
        json.dumps(
            {
                "project_name": "2026-12-15_Tahquitz_Canyon",
                "release_tier": "main_feature",
                "published_video_id": "AbCdEfGhIjK",
                "edition_urls": {"ru": "https://youtu.be/RuEdItIoN12"},
            }
        ),
        encoding="utf-8",
    )
    pair = enqueue_option_b_pair(
        metadata_path=opt_b_meta,
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    t3_en = parse_utc_iso(pair["en"]["publish_after_utc"])
    t3_ru = parse_utc_iso(pair["ru"]["publish_after_utc"])
    assert (t3_en - t2).total_seconds() >= 84.0 * 3600.0
    assert (t3_ru - t3_en).total_seconds() >= 18.0 * 3600.0

    # Removing e2 automatically rebalances t3_en earlier to take Slot #2!
    assert remove_queued_release("iwGDvMkWehg", now_utc=now, queue_path=queue_p, ledger_path=ledger_p) is True
    remaining = [it for it in load_release_queue(queue_p) if it.get("status") == "pending"]
    assert [it["video_id"] for it in remaining] == ["jx5A2EfDPsQ", "AbCdEfGhIjK", "RuEdItIoN12"]
    new_t3_en = parse_utc_iso(remaining[1]["publish_after_utc"])
    assert new_t3_en < t3_en


def test_cross_chat_line_jump_blocked_and_sleep_wake_rebalances_safely(tmp_path: Path) -> None:
    ledger_p = tmp_path / "ledger.json"
    queue_p = tmp_path / "queue.json"
    now = dt.datetime(2026, 12, 14, 18, 0, tzinfo=dt.timezone.utc)
    save_public_release_ledger([], ledger_path=ledger_p)

    # Chat A queues Video 1 EN and Video 2 EN
    e1 = enqueue_public_release(
        video_id="Vid11111111",
        project_name="2026-12-14_Part1",
        lang="en",
        delay_or_iso="+2h",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    enqueue_public_release(
        video_id="Vid22222222",
        project_name="2026-12-14_Part2",
        lang="en",
        delay_or_iso="+4h",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )

    # Chat C tries to cut in line and publish Vid33333333 public right now even though historical ledger is empty!
    with pytest.raises(ReleaseCadenceChallengeError, match="Cross-Chat FIFO Queue Ahead") as exc_info:
        check_public_release_cadence(
            project_name="2026-12-14_Part3",
            lang="en",
            release_tier="main_feature",
            target_privacy="public",
            video_id="Vid33333333",
            now_utc=now,
            ledger_path=ledger_p,
            queue_path=queue_p,
        )
    assert exc_info.value.next_fifo_slot_utc is not None

    # Simulate MacBook sleeping for 5 days across BOTH scheduled deadlines!
    wake_time = parse_utc_iso(e1["publish_after_utc"]) + dt.timedelta(days=5)
    flipped: list[str] = []
    res = run_due_release_queue(
        now_utc=wake_time,
        queue_path=queue_p,
        ledger_path=ledger_p,
        flip_fn=lambda vid: flipped.append(vid),
        check_unreleased_folders=False,
    )
    # Only Video 1 flips on wake; Video 2 is safely deferred & auto-rebalanced >= 84h after wake_time!
    assert flipped == ["Vid11111111"]
    assert len(res["deferred"]) == 1 and res["deferred"][0]["video_id"] == "Vid22222222"
    q_after = [it for it in load_release_queue(queue_p) if it.get("status") == "pending"]
    assert len(q_after) == 1 and q_after[0]["video_id"] == "Vid22222222"
    rebalanced_due = parse_utc_iso(q_after[0]["publish_after_utc"])
    assert (rebalanced_due - wake_time).total_seconds() >= 84.0 * 3600.0
    assert len(load_public_release_ledger(ledger_p)) == 1


def test_singleton_launchd_daemon_detects_and_purges_rogue_per_chat_plists(tmp_path: Path) -> None:
    la_dir = tmp_path / "LaunchAgents"
    sc_dir = tmp_path / "agvs_scheduled"
    la_dir.mkdir()
    sc_dir.mkdir()
    ledger_p = tmp_path / "ledger.json"
    queue_p = tmp_path / "queue.json"
    save_public_release_ledger([], ledger_path=ledger_p)

    # Simulate rogue per-chat plist + script + unrelated FilmCraft plist (must NOT be touched!)
    rogue_plist = la_dir / "com.akomlik.agvs.flip-dec12-en-public.plist"
    rogue_plist.write_text("<plist>upload_youtube_api.py --set-privacy</plist>", encoding="utf-8")
    rogue_script = sc_dir / "flip_dec12_en_public.py"
    rogue_script.write_text("print('rogue')", encoding="utf-8")
    rogue_log = sc_dir / "flip_dec12_en_public.log"
    rogue_log.write_text("log preserved", encoding="utf-8")
    safe_plist = la_dir / "ai.storyteller.filmcraft.control-env.plist"
    safe_plist.write_text("<plist>filmcraft</plist>", encoding="utf-8")

    detected = detect_rogue_release_schedulers(launch_agents_dir=la_dir, legacy_scripts_dir=sc_dir)
    assert detected["rogue_plists"] == [str(rogue_plist)]
    assert detected["rogue_scripts"] == [str(rogue_script)]

    inst = install_singleton_launchd_daemon(
        purge_rogue=True,
        launch_agents_dir=la_dir,
        legacy_scripts_dir=sc_dir,
        run_launchctl=False,
    )
    assert inst["label"] == CANONICAL_LAUNCHD_LABEL
    assert inst["purged_rogue_plists"] == [str(rogue_plist)]
    assert inst["purged_rogue_scripts"] == [str(rogue_script)]
    assert not rogue_plist.exists()
    assert not rogue_script.exists()
    assert rogue_log.exists()  # audit log preserved
    assert safe_plist.exists()  # FilmCraft plist untouched!

    canon_p = la_dir / f"{CANONICAL_LAUNCHD_LABEL}.plist"
    assert canon_p.exists()
    pl_data = plistlib.loads(canon_p.read_bytes())
    assert pl_data["Label"] == CANONICAL_LAUNCHD_LABEL
    assert pl_data["StartInterval"] == LAUNCHD_INTERVAL_SECONDS
    assert pl_data["RunAtLoad"] is True
    assert pl_data["ProgramArguments"][-1] == "run"

    doc = get_release_gate_doctor_report(
        queue_path=queue_p,
        ledger_path=ledger_p,
        launch_agents_dir=la_dir,
        legacy_scripts_dir=sc_dir,
        check_launchctl=False,
    )
    assert doc["healthy"] is True
    assert doc["rogue_plists"] == []


def test_facebook_promo_social_share_hold_window_24h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from agvs_core.youtube_pub import compute_social_share_hold_window

    ledger_p = tmp_path / "public_release_ledger.json"
    queue_p = tmp_path / "release_queue.json"
    monkeypatch.setenv("AGVS_PUBLIC_RELEASE_LEDGER", str(ledger_p))
    monkeypatch.setenv("AGVS_RELEASE_QUEUE_FILE", str(queue_p))

    # 1. Queued in FIFO -> +24h after scheduled public flip
    queue_p.write_text(
        json.dumps(
            {
                "queue": [
                    {
                        "video_id": "NAz9JPagY-0",
                        "project_name": "2026-12-18_Indian_Canyon_CV_Link",
                        "lang": "en",
                        "status": "pending",
                        "publish_after_utc": "2026-12-22T03:45:58Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    res_q = compute_social_share_hold_window(
        project_name="2026-12-18_Indian_Canyon_CV_Link",
        yt_url="https://www.youtube.com/watch?v=NAz9JPagY-0",
        metadata={"release_tier": "main_feature"},
    )
    assert res_q["state"] == "queued_hold_after_flip"
    assert res_q["safe_external_share_utc"] == "2026-12-23T03:45:58Z"
    assert "HOLD FACEBOOK & WHATSAPP YOUTUBE LINK UNTIL" in res_q["banner_md"]

    # 2. Already public (< 24h elapsed) vs (>= 24h elapsed)
    queue_p.write_text(json.dumps({"queue": []}), encoding="utf-8")
    ledger_p.write_text(
        json.dumps(
            {
                "releases": [
                    {
                        "video_id": "kk84nlL6zGQ",
                        "project_name": "2026-12-14_HB_Test_Chasing_Ravens",
                        "lang": "en",
                        "went_public_at_utc": "2026-12-20T15:45:00Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    res_cool = compute_social_share_hold_window(
        project_name="2026-12-14_HB_Test_Chasing_Ravens",
        yt_url="https://youtu.be/kk84nlL6zGQ",
        metadata={"release_tier": "main_feature"},
        now_utc="2026-12-21T03:00:00Z",
    )
    assert res_cool["state"] == "public_cooling_window"
    assert res_cool["safe_external_share_utc"] == "2026-12-21T15:45:00Z"

    res_ready = compute_social_share_hold_window(
        project_name="2026-12-14_HB_Test_Chasing_Ravens",
        yt_url="https://youtu.be/kk84nlL6zGQ",
        metadata={"release_tier": "main_feature"},
        now_utc="2026-12-21T16:00:00Z",
    )
    assert res_ready["state"] == "safe_to_share_now"
    assert "SAFE TO SHARE ON FACEBOOK / WHATSAPP NOW" in res_ready["banner_md"]

    # 3. Lab exercise stays permanently unlisted
    res_lab = compute_social_share_hold_window(
        project_name="2026-12-08_DJI_Remote_Test",
        yt_url="https://youtu.be/abc12345678",
        metadata={"release_tier": "lab_exercise"},
    )
    assert res_lab["state"] == "unlisted_lab_permanent"


def test_priority_lanes_and_suspended_dry_spell_reserve_vault(tmp_path: Path) -> None:
    from agvs_core.release_pacing import (
        resume_suspended_release,
        set_queued_release_priority,
        suspend_public_release,
    )

    ledger_p = tmp_path / "ledger.json"
    queue_p = tmp_path / "queue.json"
    cat_root = tmp_path / "catalog"
    hot_root = tmp_path / "movies"
    (cat_root / "2026").mkdir(parents=True)
    (hot_root / "2026").mkdir(parents=True)

    now = dt.datetime(2026, 12, 20, 18, 0, tzinfo=dt.timezone.utc)  # 10:00 PST
    save_public_release_ledger(
        [
            {
                "video_id": "kk84nlL6zGQ",
                "project_name": "2026-12-14_HB_Test_Chasing_Ravens",
                "lang": "en",
                "release_tier": "main_feature",
                "went_public_at_utc": "2026-12-20T15:45:00Z",
            }
        ],
        ledger_path=ledger_p,
    )

    # 1. Queue two normal videos (V1, V2), then enqueue an urgent video with priority='high' -> jumps to Slot #1!
    enqueue_public_release(
        video_id="NormVid1111",
        project_name="2026-12-18_Indian_Canyon_CV_Link",
        lang="en",
        priority="normal",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    enqueue_public_release(
        video_id="NormVid2222",
        project_name="2026-12-19_Recovery_Ride",
        lang="en",
        priority="normal",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    urgent = enqueue_public_release(
        video_id="HighVid9999",
        project_name="2026-12-20_Sinatra_w_Nina",
        lang="en",
        priority="high",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    pending = [it for it in load_release_queue(queue_p) if it.get("status") == "pending"]
    assert [it["video_id"] for it in pending] == ["HighVid9999", "NormVid1111", "NormVid2222"]
    t_high = parse_utc_iso(urgent["publish_after_utc"])
    t_n1 = parse_utc_iso(pending[1]["publish_after_utc"])
    t_n2 = parse_utc_iso(pending[2]["publish_after_utc"])
    assert (t_n1 - t_high).total_seconds() >= 84.0 * 3600.0
    assert (t_n2 - t_n1).total_seconds() >= 84.0 * 3600.0

    # Bumping NormVid2222 to priority='high' with move_to_front=True puts it ahead of HighVid9999!
    set_queued_release_priority(
        "NormVid2222",
        "high",
        move_to_front=True,
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    pending2 = [it for it in load_release_queue(queue_p) if it.get("status") == "pending"]
    assert [it["video_id"] for it in pending2] == ["NormVid2222", "HighVid9999", "NormVid1111"]

    # Clear active pending queue to test Dry-Spell Reserve Vault ('suspended')
    for vid in ("NormVid2222", "HighVid9999", "NormVid1111"):
        remove_queued_release(vid, now_utc=now, queue_path=queue_p, ledger_path=ledger_p)

    # 2. Park W6NAJOboyWA (2026-12-17_CV_Link_Opener) in suspended reserve vault
    susp = suspend_public_release(
        video_id="W6NAJOboyWA",
        project_name="2026-12-17_CV_Link_Opener",
        lang="en",
        now_utc=now,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    assert susp["status"] == "suspended"

    # Create a newer unpublished raw project folder (2026-12-19_Circus) -> blocks dry-spell auto-release even after 90h!
    circus_raw = hot_root / "2026" / "2026-12-19_Circus"
    circus_raw.mkdir()
    (circus_raw / "IMG_0001.MOV").write_bytes(b"\x00" * 64)

    t_after_96h = dt.datetime(2026, 12, 24, 18, 0, tzinfo=dt.timezone.utc)  # Dec 24 10:00 PST (> 84h after Dec 20)
    flipped_1: list[str] = []
    r_blocked = run_due_release_queue(
        now_utc=t_after_96h,
        queue_path=queue_p,
        ledger_path=ledger_p,
        flip_fn=lambda vid: flipped_1.append(vid),
        check_unreleased_folders=True,
        catalog_root=cat_root,
        hot_media_root=hot_root,
        local_tz=PST,
    )
    assert flipped_1 == []
    assert len(r_blocked["suspended_held"]) == 1
    assert "2026-12-19_Circus" in r_blocked["suspended_held"][0]["reason"]

    # Once 2026-12-19_Circus goes public AND >= 84h more elapse with zero newer projects, W6NAJOboyWA auto-flips!
    save_public_release_ledger(
        load_public_release_ledger(ledger_p)
        + [
            {
                "video_id": "CircusVid01",
                "project_name": "2026-12-19_Circus",
                "lang": "en",
                "release_tier": "main_feature",
                "went_public_at_utc": "2026-12-24T18:00:00Z",
            }
        ],
        ledger_path=ledger_p,
    )
    t_dry_spell = dt.datetime(2026, 12, 28, 18, 30, tzinfo=dt.timezone.utc)  # +96.5h (>= 84h) at 10:30 PST!
    flipped_2: list[str] = []
    r_released = run_due_release_queue(
        now_utc=t_dry_spell,
        queue_path=queue_p,
        ledger_path=ledger_p,
        flip_fn=lambda vid: flipped_2.append(vid),
        check_unreleased_folders=True,
        catalog_root=cat_root,
        hot_media_root=hot_root,
        local_tz=PST,
    )
    assert flipped_2 == ["W6NAJOboyWA"]
    assert r_released["flipped"][0]["auto_released_from_suspended"] is True

    # Also verify manual `resume_suspended_release` with priority='high'
    suspend_public_release(
        video_id="Reserve0002",
        project_name="2026-12-16_Reserve_Two",
        lang="en",
        now_utc=t_dry_spell,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    resumed = resume_suspended_release(
        "Reserve0002",
        priority="high",
        move_to_front=True,
        now_utc=t_dry_spell,
        queue_path=queue_p,
        ledger_path=ledger_p,
        local_tz=PST,
    )
    assert resumed["status"] == "pending" and resumed["priority"] == "high"
