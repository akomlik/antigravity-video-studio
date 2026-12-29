"""Fast (< 1.5s) unit & multi-process integration tests for `agvs_core.concurrency` (`agvs-semaphore`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agvs_core.concurrency import (
    KNOWN_RESOURCES,
    SemaphoreTimeoutError,
    acquire_resource,
    detect_unmanaged_busy_processes,
    inspect_all_semaphores,
    main as semaphore_cli_main,
)


def test_reentrant_same_pid_pass_through(tmp_path: Path) -> None:
    sdir = tmp_path / "conc"
    with acquire_resource(
        "gpu_render",
        project="2026-12-10_Movie_A",
        operation="outer-export",
        state_dir=sdir,
        quiet=True,
        unmanaged_detector=lambda _r, _reg: [],
    ) as outer:
        assert outer.ticket == 1
        assert outer.reentrant is False

        with acquire_resource(
            "gpu_render",
            project="2026-12-10_Movie_A",
            operation="nested-proof-frame",
            state_dir=sdir,
            quiet=True,
            unmanaged_detector=lambda _r, _reg: [],
        ) as inner:
            assert inner.ticket == 1
            assert inner.reentrant is True

        # Outer lease must still hold the queue file until outer context exits
        q = json.loads((sdir / "gpu_render.queue.json").read_text(encoding="utf-8"))
        assert q["holder"] is not None
        assert q["holder"]["pid"] == os.getpid()

    q_after = json.loads((sdir / "gpu_render.queue.json").read_text(encoding="utf-8"))
    assert q_after["holder"] is None
    assert q_after["last_completed"]["ticket"] == 1


def test_dead_pid_and_birth_sig_mismatch_auto_eviction(tmp_path: Path) -> None:
    sdir = tmp_path / "conc_dead"
    sdir.mkdir(parents=True)
    # Seed a crashed holder PID (999991) and a dead waiter #2 (999992) + reused-PID holder check
    (sdir / "network_upload.queue.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "resource": "network_upload",
                "next_ticket": 3,
                "holder": {
                    "ticket": 1,
                    "pid": os.getpid(),
                    "birth_sig": "Mon Jan  1 00:00:00 1999",  # Mismatched birth signature -> PID reused!
                    "project": "Crashed_Chat_1",
                    "operation": "youtube-4k-upload",
                    "acquired_at_utc": "2026-12-16T00:00:00Z",
                },
                "waiters": [
                    {
                        "ticket": 2,
                        "pid": 999992,
                        "birth_sig": "dead",
                        "project": "Crashed_Chat_2",
                        "operation": "flickr-upload",
                        "enqueued_at_utc": "2026-12-16T00:01:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with acquire_resource(
        "network_upload",
        project="2026-12-16_Live_Chat_3",
        operation="youtube-4k-upload",
        state_dir=sdir,
        poll_interval_s=0.03,
        quiet=True,
        unmanaged_detector=lambda _r, _reg: [],
    ) as lease:
        assert lease.ticket == 3
        q = json.loads((sdir / "network_upload.queue.json").read_text(encoding="utf-8"))
        assert q["holder"]["ticket"] == 3
        assert q["holder"]["project"] == "2026-12-16_Live_Chat_3"
        assert q["waiters"] == []


def test_multi_process_strict_fifo_ticket_order(tmp_path: Path) -> None:
    sdir = tmp_path / "conc_mp"
    sdir.mkdir(parents=True)
    log_file = tmp_path / "order.jsonl"

    worker_code = """
import json, os, sys, time
from pathlib import Path
from agvs_core.concurrency import acquire_resource

label = sys.argv[1]
sdir = Path(sys.argv[2])
log_file = Path(sys.argv[3])
hold_s = float(sys.argv[4])
ready_flag = Path(sys.argv[5])

# Signal parent as soon as worker starts about to enter acquire_resource
ready_flag.write_text("1", encoding="utf-8")
with acquire_resource(
    "gpu_render",
    project=label,
    operation="4k-export",
    state_dir=sdir,
    poll_interval_s=0.03,
    quiet=True,
    unmanaged_detector=lambda _r, _reg: [],
) as lease:
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "enter", "label": label, "ticket": lease.ticket, "t": time.monotonic()}) + "\\n")
    time.sleep(hold_s)
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "exit", "label": label, "ticket": lease.ticket, "t": time.monotonic()}) + "\\n")
"""
    env = {**os.environ, "AGVS_IGNORE_UNMANAGED_PROCS": "1"}
    procs: list[subprocess.Popen[str]] = []

    # Spawn Chat A (holds lock for 0.30s), then enqueue Chat B and Chat C in strict order
    for idx, (lbl, hold) in enumerate([("Chat_A", 0.30), ("Chat_B", 0.08), ("Chat_C", 0.05)], start=1):
        flag = tmp_path / f"ready_{idx}.txt"
        p = subprocess.Popen(
            [sys.executable, "-c", worker_code, lbl, str(sdir), str(log_file), str(hold), str(flag)],
            env=env,
            text=True,
        )
        procs.append(p)
        deadline = time.monotonic() + 3.0
        while not flag.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        # Ensure ticket assignment completes in arrival order A -> B -> C
        time.sleep(0.07)

    for p in procs:
        assert p.wait(timeout=8.0) == 0

    events = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [e["label"] for e in events] == ["Chat_A", "Chat_A", "Chat_B", "Chat_B", "Chat_C", "Chat_C"]
    assert [e["event"] for e in events] == ["enter", "exit", "enter", "exit", "enter", "exit"]
    assert [e["ticket"] for e in events if e["event"] == "enter"] == [1, 2, 3]


def test_sibling_antigravity_chat_unmanaged_process_detection() -> None:
    my_pid = os.getpid()
    shared_lang_server = 24621
    # Simulate two sibling Antigravity chats sharing one `language_server` parent PID:
    # - Our chat: 24621 -> 40001 (zsh) -> my_pid
    # - Sibling chat: 24621 -> 35217 (build_timeline.py --render-export) -> 35730 (filmcraft-cli export)
    fake_ps = [
        (1, 0, "/sbin/launchd"),
        (shared_lang_server, 1, "language_server_macos_arm"),
        (40001, shared_lang_server, "/bin/zsh -c test"),
        (my_pid, 40001, "pytest tests/test_concurrency.py"),
        (
            35217,
            shared_lang_server,
            "./.venv/bin/python .agents/skills/build-timeline/scripts/build_timeline.py --project-dir 04_Project_Catalog/2026/2026-12-14_HB_Test_Chasing_Ravens --render-export --no-open-gui",
        ),
        (
            35730,
            35217,
            "/Users/akomlik/.local/bin/filmcraft-cli --project .../2026-12-14_HB_Test_Chasing_Ravens.fcproj export .../2026-12-14_HB_Test_Chasing_Ravens.mp4",
        ),
    ]
    detected = detect_unmanaged_busy_processes("gpu_render", registered_pids=set(), ps_Table_override=fake_ps)
    assert len(detected) >= 1
    assert detected[0]["project"] == "2026-12-14_HB_Test_Chasing_Ravens"
    assert detected[0]["pid"] in {35217, 35730}

    # Once sibling PID 35217 is registered in the semaphore queue, neither 35217 nor its child 35730 is double-counted as unmanaged!
    detected_when_registered = detect_unmanaged_busy_processes(
        "gpu_render",
        registered_pids={35217},
        ps_Table_override=fake_ps,
    )
    assert detected_when_registered == []


def test_shell_wrapper_parent_of_registered_waiter_never_causes_false_unmanaged_deadlock() -> None:
    """
    Regression test for Dec 28 `zsh -c "... && upload_youtube_api.py ..."` 3-way deadlock:
    Waiter #1 (Flickr upload, PID 36865) must NEVER treat Waiter #2's parent `zsh -c` wrapper
    (PID 36835, parent of registered waiter PID 42553) or an unstarted `zsh -c` chain as an
    active unmanaged `network_upload` process.
    """
    my_pid = os.getpid()
    shared_lang_server = 97254
    fake_ps = [
        (1, 0, "/sbin/launchd"),
        (shared_lang_server, 1, "language_server_macos_arm"),
        (36864, shared_lang_server, "zsh -c ./.venv/bin/python upload_flickr_api.py --project-dir 2026-12-27_CV_Link_w_Nina"),
        (my_pid, 36864, "./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py"),
        (
            36835,
            shared_lang_server,
            "zsh -c git push && ./.venv/bin/python .agents/skills/publish-youtube/scripts/upload_youtube_api.py --metadata 2026-12-27_CV_Link_w_Nina_Strava_Cut/youtube_metadata.json",
        ),
        (
            42553,
            36835,
            "./.venv/bin/python .agents/skills/publish-youtube/scripts/upload_youtube_api.py --metadata 2026-12-27_CV_Link_w_Nina_Strava_Cut/youtube_metadata.json",
        ),
    ]
    detected = detect_unmanaged_busy_processes(
        "network_upload",
        registered_pids={my_pid, 42553},
        ps_Table_override=fake_ps,
    )
    assert detected == []


def test_post_release_flickr_poller_in_last_completed_does_not_block_next_upload(tmp_path: Path) -> None:
    """
    Once `upload_flickr_api.py` finishes streaming bytes and releases `network_upload` (recorded in
    `last_completed`), its 15-30 min `video.ready` JSON polling phase must not block YouTube uploads.
    """
    from agvs_core.concurrency import _collect_registered_pids

    state = {
        "holder": None,
        "waiters": [],
        "last_completed": {
            "ticket": 184,
            "pid": 36865,
            "project": "2026-12-27_CV_Link_w_Nina_RU_1080p",
            "operation": "flickr-video-upload",
        },
    }
    reg = _collect_registered_pids(state)
    assert 36865 in reg
    fake_ps = [
        (1, 0, "/sbin/launchd"),
        (36865, 1, "./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py --project-dir x"),
    ]
    assert detect_unmanaged_busy_processes("network_upload", registered_pids=reg, ps_Table_override=fake_ps) == []


def test_timeout_cleans_up_waiter_ticket_and_cli_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    sdir = tmp_path / "conc_cli"
    monkeypatch.setenv("AGVS_CONCURRENCY_DIR", str(sdir))
    monkeypatch.setenv("AGVS_IGNORE_UNMANAGED_PROCS", "1")

    # Simulate an active external holder via custom unmanaged_detector -> timeout cleans up waiter
    with pytest.raises(SemaphoreTimeoutError):
        with acquire_resource(
            "gpu_render",
            project="Timeout_Test",
            operation="4k-export",
            state_dir=sdir,
            timeout_s=0.08,
            poll_interval_s=0.02,
            quiet=True,
            unmanaged_detector=lambda _r, _reg: [{"pid": 88888, "project": "Other_Movie", "command": "filmcraft-cli export"}],
        ):
            pass

    snap = inspect_all_semaphores(state_dir=sdir)
    assert set(snap["queues"].keys()) == set(KNOWN_RESOURCES)
    assert snap["queues"]["gpu_render"]["waiters"] == []

    rc = semaphore_cli_main(["status", "--json"])
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["concurrency_dir"] == str(sdir.resolve())


def test_birth_signature_is_utc_timezone_invariant(monkeypatch: pytest.MonkeyPatch) -> None:
    """Crossing a road-trip timezone border (e.g. America/Phoenix MST <-> America/Los_Angeles PST) must never alter birth_sig."""
    from agvs_core.concurrency import get_pid_birth_signature, is_pid_alive

    monkeypatch.setenv("TZ", "America/Phoenix")
    sig_mst = get_pid_birth_signature(os.getpid())
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    sig_pst = get_pid_birth_signature(os.getpid())
    assert sig_mst
    assert sig_mst == sig_pst
    assert is_pid_alive(os.getpid(), sig_mst) is True


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/caffeinate").exists(), reason="macOS caffeinate test")
def test_battery_wake_guard_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Active gpu_render / network_upload leases must spawn caffeinate -dim -w <pid> and terminate it cleanly on release."""
    from agvs_core.concurrency import _start_battery_wake_guard, _stop_battery_wake_guard

    monkeypatch.setenv("AGVS_TEST_CAFFEINATE", "1")
    monkeypatch.delenv("AGVS_DISABLE_CAFFEINATE", raising=False)
    assert _start_battery_wake_guard("archive_ledger", os.getpid()) is None

    proc = _start_battery_wake_guard("network_upload", os.getpid())
    assert proc is not None
    try:
        assert proc.poll() is None
    finally:
        _stop_battery_wake_guard(proc)
    assert proc.poll() is not None


