"""
agvs_core/concurrency.py
Project-Wide Cross-Chat Execution FIFO & Resource Semaphore Coordinator (`agvs-semaphore`).

Allows >1 isolated Antigravity chat threads, background workflows, and CLI sessions to run
`/build-timeline`, `agvs_core.qa_critic`, 4K FilmCraft renders, YouTube/Flickr uploads, and
Lightroom imports simultaneously overnight with ZERO manual coordination:

  1. `gpu_render`        — Serializes Apple Silicon VideoToolbox & Metal WGSL heavy video jobs
                           (`filmcraft-cli export`, `filmcraft-cli render`, 720p QA proxy renders,
                           4K multi-cam composites, and Flickr 1080p hardware transcodes) in strict
                           arrival (FIFO ticket) order so GPU/unified memory never thrashes.
  2. `network_upload`    — Serializes multi-hundred-MB outbound uploads (`qa_critic` Gemini Files API
                           proxy upload, YouTube Data API v3 4K upload, Flickr video upload) so two
                           chats never split a 10 Mb/s hotel/hotspot uplink and time out.
  3. `filmcraft_gui`     — Serializes `127.0.0.1:9876` live FilmCraft desktop app `file.open` calls
                           and defers GUI switching when a sibling chat is actively mid-build/render.
  4. `lightroom_catalog` — Serializes Adobe Lightroom Classic `.lrcat` & `Previous Import` writes.
  5. `archive_ledger`    — Serializes shared JSON catalog index mutations (`yt_archive_index.json`,
                           `flickr_archive_index.json`, `music_catalog.json`).

Crash-Safety & Anti-Deadlock Guarantees:
  - Short-held POSIX `fcntl.flock` control mutexes guard atomic JSON ticket queues in
    `~/.config/antigravity_studio/concurrency/` (overrideable via `AGVS_CONCURRENCY_DIR`).
  - Re-entrant per-PID ownership: nested calls inside the same Python process pass through in 0 ms
    without self-deadlock (fork-safe via explicit `os.getpid()` keying).
  - Dead-PID & PID-reuse auto-eviction: every poll checks `os.kill(pid, 0)` + macOS `ps lstart`
    birth signature, automatically evicting crashed/cancelled chat holders and promoting the next
    FIFO ticket cleanly.
  - Legacy unmanaged process detection: detects pre-existing unmanaged `filmcraft-cli export`,
    `build_timeline.py --render-export`, or `upload_youtube_api.py` processes and waits politely.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import errno
import fcntl
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

KNOWN_RESOURCES: tuple[str, ...] = (
    "gpu_render",
    "network_upload",
    "filmcraft_gui",
    "lightroom_catalog",
    "archive_ledger",
)

RESOURCE_DESCRIPTIONS: dict[str, str] = {
    "gpu_render": "Apple Silicon VideoToolbox / Metal WGSL 4K & proxy video encoder",
    "network_upload": "Outbound heavy media upload pipe (Gemini Files API / YouTube / Flickr)",
    "filmcraft_gui": "Live FilmCraft desktop app (127.0.0.1:9876) active project focus",
    "lightroom_catalog": "Adobe Lightroom Classic singleton catalog & Previous Import staging",
    "archive_ledger": "Shared JSON archive ledgers (yt_archive_index / flickr_archive_index)",
}

DEFAULT_TIMEOUT_S: float = 14400.0  # 4 hours max overnight multi-movie queue wait
DEFAULT_POLL_INTERVAL_S: float = 1.5
_WAKE_GUARD_RESOURCES: frozenset[str] = frozenset({"gpu_render", "network_upload"})

_PROCESS_LOCK = threading.RLock()
# Keyed by `(pid, resource)` so forked children never inherit parent re-entrancy state
_LOCAL_HELD_DEPTH: dict[tuple[int, str], int] = {}
_LOCAL_HELD_TICKET: dict[tuple[int, str], int] = {}


class SemaphoreTimeoutError(TimeoutError):
    """Raised when waiting for a cross-chat FIFO resource exceeds `timeout_s`."""


@dataclasses.dataclass(frozen=True)
class LeaseHandle:
    """Metadata returned upon acquiring a cross-chat FIFO resource semaphore."""

    resource: str
    ticket: int
    pid: int
    project: str
    operation: str
    waited_s: float
    reentrant: bool = False


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _utc_iso(ts: Optional[dt.datetime] = None) -> str:
    val = ts or _utc_now()
    if val.tzinfo is None:
        val = val.replace(tzinfo=dt.timezone.utc)
    return val.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_iso(raw: str | None) -> Optional[dt.datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def get_concurrency_dir(*, create: bool = True) -> Path:
    """Resolve shared cross-chat concurrency state directory outside Google Drive & CrashPlan."""
    override = os.environ.get("AGVS_CONCURRENCY_DIR", "").strip()
    if override:
        base = Path(override).expanduser().resolve()
    else:
        base = Path.home() / ".config" / "antigravity_studio" / "concurrency"
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def semaphores_disabled(*, explicit_state_dir: Path | None = None) -> bool:
    if os.environ.get("AGVS_DISABLE_SEMAPHORES", "").strip().lower() in {"1", "true", "yes"}:
        return True
    # Keep mocked unit tests (< 3s) isolated from real background 4K renders running in sibling chats,
    # while allowing `tests/test_concurrency.py` (which passes `state_dir` or `AGVS_CONCURRENCY_DIR`) full execution.
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and explicit_state_dir is None
        and not os.environ.get("AGVS_CONCURRENCY_DIR", "").strip()
    ):
        return True
    return False


def _start_battery_wake_guard(
    resource: str,
    pid: int,
    *,
    caffeinate_bin: str = "/usr/bin/caffeinate",
) -> Optional[subprocess.Popen[bytes]]:
    """
    Assert macOS `PreventUserIdleDisplaySleep` (`-d`), `PreventUserIdleSystemSleep` (`-i`), and
    `PreventDiskIdle` (`-m`) bound to `pid` (`-w <pid>`) while waiting for or holding `gpu_render`
    or `network_upload`. On macOS battery power (`displaysleep=2`, `womp=0`, `networkoversleep=0`),
    display sleep after 2 minutes of trackpad inactivity drops Wi-Fi (`en0`) mid-upload unless `-d`
    is asserted; `-w <pid>` guarantees instant auto-release even if Python crashes or is SIGKILLed.
    """
    if resource not in _WAKE_GUARD_RESOURCES:
        return None
    if os.environ.get("AGVS_DISABLE_CAFFEINATE", "").strip().lower() in {"1", "true", "yes"}:
        return None
    if "PYTEST_CURRENT_TEST" in os.environ and os.environ.get("AGVS_TEST_CAFFEINATE", "").strip() != "1":
        return None
    if sys.platform != "darwin" or not Path(caffeinate_bin).exists():
        return None
    try:
        return subprocess.Popen(
            [caffeinate_bin, "-dim", "-w", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None


def _stop_battery_wake_guard(proc: Optional[subprocess.Popen[bytes]]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=1.5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _validate_resource(resource: str) -> str:
    clean = str(resource or "").strip().lower()
    if clean not in KNOWN_RESOURCES:
        raise ValueError(f"Unknown AGVS semaphore resource '{resource}'. Expected one of {KNOWN_RESOURCES}.")
    return clean


def get_pid_birth_signature(pid: int) -> str:
    """Return UTC-pinned OS process start-time signature (`TZ=UTC ps -p <pid> -o lstart=`) to defeat PID-reuse & road-trip TZ-shift races."""
    if pid <= 0:
        return ""
    try:
        res = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
            env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def is_pid_alive(pid: int, expected_birth_sig: str = "") -> bool:
    """Verify whether `pid` is still alive and matches `expected_birth_sig` (if recorded)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists under another UID
        pass
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False

    if expected_birth_sig:
        live_sig = get_pid_birth_signature(pid)
        # If `ps` returned empty, process just exited between `os.kill` and `ps`
        if not live_sig:
            return False
        if live_sig != expected_birth_sig:
            return False
    return True


def _get_ancestor_pids(start_pid: Optional[int] = None) -> set[int]:
    """Collect `{pid, ppid, ...}` up to launchd (`1`) so we never treat our own parent wrapper as external."""
    pid = int(start_pid if start_pid is not None else os.getpid())
    ancestors: set[int] = {pid}
    try:
        res = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid="],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.5,
        )
        parent_map: dict[int, int] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                parent_map[int(parts[0])] = int(parts[1])
        cur = pid
        for _ in range(32):
            ppid = parent_map.get(cur, 0)
            if ppid <= 1 or ppid in ancestors:
                break
            ancestors.add(ppid)
            cur = ppid
    except Exception:
        ancestors.add(os.getppid())
    return ancestors


_UNMANAGED_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "gpu_render": (
        re.compile(r"filmcraft-cli\b.*\bexport\b", re.IGNORECASE),
        re.compile(r"build_timeline\.py\b.*--render-(?:export|en-only|ru-only|es-only)\b"),
    ),
    "network_upload": (
        re.compile(r"(?:upload_youtube_api\.py|agvs_core\.youtube_pub)\b"),
        re.compile(r"(?:upload_flickr_api\.py|agvs_core\.flickr_pub)\b"),
    ),
}


_SHELL_WRAPPER_RE = re.compile(r"^(?:\S+/)?(?:z?sh|bash|dash|fish)\s+-c\b")


def detect_unmanaged_busy_processes(
    resource: str,
    *,
    registered_pids: set[int] | None = None,
    ps_Table_override: list[tuple[int, int, str]] | None = None,
) -> list[dict[str, Any]]:
    """
    Detect pre-existing unmanaged heavy processes (e.g. a render/upload started before `agvs-semaphore`
    or invoked directly via raw `filmcraft-cli export`) so FIFO callers wait cleanly behind them too.
    """
    if os.environ.get("AGVS_IGNORE_UNMANAGED_PROCS", "").strip() == "1" and ps_Table_override is None:
        return []
    patterns = _UNMANAGED_PATTERNS.get(resource)
    if not patterns:
        return []

    reg = set(registered_pids or set())
    my_pid = os.getpid()
    ancestors = _get_ancestor_pids(my_pid) if ps_Table_override is None else {my_pid}

    rows: list[tuple[int, int, str]] = []
    if ps_Table_override is not None:
        rows = list(ps_Table_override)
    else:
        try:
            res = subprocess.run(
                ["ps", "-ax", "-o", "pid=,ppid=,command="],
                capture_output=True,
                text=True,
                check=False,
                timeout=2.5,
            )
            for line in res.stdout.splitlines():
                m = re.match(r"^\s*(\d+)\s+(\d+)\s+(.+?)\s*$", line)
                if m:
                    rows.append((int(m.group(1)), int(m.group(2)), m.group(3)))
        except Exception:
            return []

    # Build parent & descendant maps from `rows`. Walk UPWARD from `{my_pid} | reg` so parent wrappers
    # of registered FIFO waiters/holders are never mistaken for external jobs, and walk DOWNWARD ONLY
    # from `{my_pid} | reg` (never downward from shared `language_server` ancestors!).
    parent_by_pid: dict[int, int] = {}
    children_by_ppid: dict[int, list[int]] = {}
    for pid_i, ppid_i, _cmd in rows:
        parent_by_pid[pid_i] = ppid_i
        children_by_ppid.setdefault(ppid_i, []).append(pid_i)

    managed_roots = {my_pid} | reg
    for root_pid in managed_roots:
        cur_p = root_pid
        for _ in range(32):
            pp = parent_by_pid.get(cur_p, 0)
            if pp <= 1 or pp in ancestors:
                break
            ancestors.add(pp)
            cur_p = pp

    descendants: set[int] = set(managed_roots)
    stack = list(managed_roots)
    while stack:
        cur = stack.pop()
        for ch in children_by_ppid.get(cur, ()):
            if ch not in descendants:
                descendants.add(ch)
                stack.append(ch)

    ignored_all: set[int] = ancestors | descendants

    unmanaged: list[dict[str, Any]] = []
    for pid_i, _ppid_i, cmd_s in rows:
        if pid_i in ignored_all:
            continue
        if _SHELL_WRAPPER_RE.match(cmd_s):
            continue
        if "agvs-semaphore" in cmd_s or "agvs_core.concurrency" in cmd_s:
            continue
        if any(p.search(cmd_s) for p in patterns):
            proj_match = re.search(r"(20\d{2}-\d{2}-\d{2}_[A-Za-z0-9_-]+)", cmd_s)
            unmanaged.append(
                {
                    "pid": pid_i,
                    "project": proj_match.group(1) if proj_match else "external-job",
                    "command": cmd_s[:160],
                }
            )
    return unmanaged


@contextlib.contextmanager
def _control_file_lock(resource: str, state_dir: Path) -> Iterator[None]:
    lock_file = state_dir / f"{resource}.ctl.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _default_queue_state(resource: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "resource": resource,
        "next_ticket": 1,
        "holder": None,
        "waiters": [],
        "last_completed": None,
        "updated_at_utc": _utc_iso(),
    }


def _load_queue_state(resource: str, state_dir: Path) -> dict[str, Any]:
    qfile = state_dir / f"{resource}.queue.json"
    if not qfile.exists():
        return _default_queue_state(resource)
    try:
        data = json.loads(qfile.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_queue_state(resource)
        data.setdefault("schema_version", 1)
        data.setdefault("resource", resource)
        data.setdefault("next_ticket", 1)
        data.setdefault("holder", None)
        if not isinstance(data.get("waiters"), list):
            data["waiters"] = []
        return data
    except Exception:
        return _default_queue_state(resource)


def _save_queue_state(resource: str, state_dir: Path, state: dict[str, Any]) -> None:
    state["updated_at_utc"] = _utc_iso()
    qfile = state_dir / f"{resource}.queue.json"
    tmp = state_dir / f".{resource}.queue.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, qfile)


def _sweep_dead_entries(
    state: dict[str, Any],
    *,
    alive_fn: Callable[[int, str], bool] = is_pid_alive,
    protect_waiter_ticket: Optional[tuple[int, int]] = None,
) -> list[str]:
    """Evict crashed/terminated holder or waiter PIDs so the FIFO queue never deadlocks."""
    evicted: list[str] = []
    holder = state.get("holder")
    if isinstance(holder, dict):
        h_pid = int(holder.get("pid", 0) or 0)
        h_sig = str(holder.get("birth_sig") or "")
        if not alive_fn(h_pid, h_sig):
            evicted.append(f"holder ticket #{holder.get('ticket')} (PID {h_pid}, {holder.get('project')})")
            state["holder"] = None

    surviving_waiters: list[dict[str, Any]] = []
    for w in state.get("waiters") or []:
        if not isinstance(w, dict):
            continue
        w_ticket = int(w.get("ticket", -1))
        w_pid = int(w.get("pid", 0) or 0)
        if protect_waiter_ticket is not None and (w_ticket, w_pid) == protect_waiter_ticket:
            surviving_waiters.append(w)
            continue
        w_sig = str(w.get("birth_sig") or "")
        if alive_fn(w_pid, w_sig):
            surviving_waiters.append(w)
        else:
            evicted.append(f"waiter ticket #{w.get('ticket')} (PID {w_pid}, {w.get('project')})")
    surviving_waiters.sort(key=lambda x: int(x.get("ticket", 0)))
    state["waiters"] = surviving_waiters
    return evicted


def _collect_registered_pids(state: dict[str, Any]) -> set[int]:
    pids: set[int] = set()
    holder = state.get("holder")
    if isinstance(holder, dict) and holder.get("pid"):
        pids.add(int(holder["pid"]))
    for w in state.get("waiters") or []:
        if isinstance(w, dict) and w.get("pid"):
            pids.add(int(w["pid"]))
    # A managed script that already released its semaphore lease (e.g. `upload_flickr_api.py`
    # polling tiny JSON status checks for server-side `video.ready == 1` after finishing its
    # `network_upload` stream) must not be mistaken for an unmanaged external upload/render.
    last_done = state.get("last_completed")
    if isinstance(last_done, dict) and last_done.get("pid"):
        pids.add(int(last_done["pid"]))
    return pids


@contextlib.contextmanager
def acquire_resource(
    resource: str,
    *,
    project: str | Path | None = None,
    operation: str = "",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    state_dir: Path | None = None,
    quiet: bool = False,
    alive_fn: Callable[[int, str], bool] = is_pid_alive,
    unmanaged_detector: Optional[Callable[[str, set[int]], list[dict[str, Any]]]] = None,
) -> Iterator[LeaseHandle]:
    """
    Acquire exclusive cross-chat FIFO access to `resource`.
    Blocks politely in ticket order until earlier chats finish, auto-evicting crashed PIDs.
    """
    res_name = _validate_resource(resource)
    my_pid = os.getpid()
    proj_label = (
        Path(project).name
        if isinstance(project, Path)
        else (str(project).strip().rstrip("/").split("/")[-1] if project else "studio")
    ) or "studio"
    op_label = str(operation or res_name).strip()

    if semaphores_disabled(explicit_state_dir=state_dir):
        yield LeaseHandle(
            resource=res_name,
            ticket=0,
            pid=my_pid,
            project=proj_label,
            operation=op_label,
            waited_s=0.0,
            reentrant=True,
        )
        return

    key = (my_pid, res_name)
    with _PROCESS_LOCK:
        cur_depth = _LOCAL_HELD_DEPTH.get(key, 0)
        if cur_depth > 0:
            _LOCAL_HELD_DEPTH[key] = cur_depth + 1
            reentrant_ticket = _LOCAL_HELD_TICKET.get(key, 0)
        else:
            reentrant_ticket = -1

    if reentrant_ticket >= 0:
        try:
            yield LeaseHandle(
                resource=res_name,
                ticket=reentrant_ticket,
                pid=my_pid,
                project=proj_label,
                operation=op_label,
                waited_s=0.0,
                reentrant=True,
            )
        finally:
            with _PROCESS_LOCK:
                rem = _LOCAL_HELD_DEPTH.get(key, 1) - 1
                if rem <= 0:
                    _LOCAL_HELD_DEPTH.pop(key, None)
                else:
                    _LOCAL_HELD_DEPTH[key] = rem
        return

    sdir = Path(state_dir).expanduser().resolve() if state_dir is not None else get_concurrency_dir(create=True)
    sdir.mkdir(parents=True, exist_ok=True)
    birth_sig = get_pid_birth_signature(my_pid)
    t_start = time.monotonic()
    wake_guard_proc = _start_battery_wake_guard(res_name, my_pid)

    def _check_unmanaged(reg_pids: set[int]) -> list[dict[str, Any]]:
        if unmanaged_detector is not None:
            return unmanaged_detector(res_name, reg_pids)
        return detect_unmanaged_busy_processes(res_name, registered_pids=reg_pids)

    ticket = 0
    acquired_immediately = False
    blocker_desc = ""

    with _control_file_lock(res_name, sdir):
        state = _load_queue_state(res_name, sdir)
        evicted = _sweep_dead_entries(state, alive_fn=alive_fn)
        if evicted and not quiet:
            print(f"  [AGVS-FIFO] Auto-evicted stale {res_name} entries: {', '.join(evicted)}", flush=True)

        ticket = int(state.get("next_ticket", 1))
        state["next_ticket"] = ticket + 1
        now_iso = _utc_iso()
        reg_pids = _collect_registered_pids(state) | {my_pid}
        unmanaged = _check_unmanaged(reg_pids)

        if state["holder"] is None and not state["waiters"] and not unmanaged:
            state["holder"] = {
                "ticket": ticket,
                "pid": my_pid,
                "birth_sig": birth_sig,
                "project": proj_label,
                "operation": op_label,
                "enqueued_at_utc": now_iso,
                "acquired_at_utc": now_iso,
                "heartbeat_utc": now_iso,
            }
            acquired_immediately = True
        else:
            state["waiters"].append(
                {
                    "ticket": ticket,
                    "pid": my_pid,
                    "birth_sig": birth_sig,
                    "project": proj_label,
                    "operation": op_label,
                    "enqueued_at_utc": now_iso,
                    "heartbeat_utc": now_iso,
                }
            )
            if isinstance(state["holder"], dict):
                h = state["holder"]
                blocker_desc = (
                    f"ticket #{h.get('ticket')} ({h.get('project')} · {h.get('operation')}, PID {h.get('pid')})"
                )
            elif unmanaged:
                u0 = unmanaged[0]
                blocker_desc = f"active external job ({u0['project']}, PID {u0['pid']})"
            elif state["waiters"]:
                w0 = state["waiters"][0]
                blocker_desc = f"ticket #{w0.get('ticket')} ({w0.get('project')})"
        _save_queue_state(res_name, sdir, state)

    if not acquired_immediately and not quiet:
        print(
            f"  [AGVS-FIFO] Queued ticket #{ticket} on '{res_name}' for '{proj_label}' ({op_label}) — "
            f"waiting behind {blocker_desc}...",
            flush=True,
        )

    acquired = acquired_immediately
    last_status_log_t = t_start
    try:
        while not acquired:
            elapsed = time.monotonic() - t_start
            if elapsed > timeout_s:
                # Clean up our waiter ticket before raising TimeoutError
                with _control_file_lock(res_name, sdir):
                    st_to = _load_queue_state(res_name, sdir)
                    st_to["waiters"] = [
                        w for w in st_to.get("waiters", []) if int(w.get("ticket", -1)) != ticket
                    ]
                    _save_queue_state(res_name, sdir, st_to)
                raise SemaphoreTimeoutError(
                    f"Timed out after {elapsed:.1f}s waiting for '{res_name}' FIFO ticket #{ticket} ({proj_label})."
                )

            jitter = random.uniform(0.85, 1.15)
            time.sleep(max(0.02, poll_interval_s * jitter))

            with _control_file_lock(res_name, sdir):
                state = _load_queue_state(res_name, sdir)
                evicted = _sweep_dead_entries(
                    state,
                    alive_fn=alive_fn,
                    protect_waiter_ticket=(ticket, my_pid),
                )
                if evicted and not quiet:
                    print(f"  [AGVS-FIFO] Auto-evicted stale {res_name} entries: {', '.join(evicted)}", flush=True)

                now_iso = _utc_iso()
                birth_sig = get_pid_birth_signature(my_pid) or birth_sig
                # Refresh our waiter heartbeat & birth_sig (re-inserting if file was reset)
                found_self = False
                for w in state["waiters"]:
                    if int(w.get("ticket", -1)) == ticket and int(w.get("pid", -1)) == my_pid:
                        w["heartbeat_utc"] = now_iso
                        w["birth_sig"] = birth_sig
                        found_self = True
                        break
                if not found_self:
                    state["waiters"].append(
                        {
                            "ticket": ticket,
                            "pid": my_pid,
                            "birth_sig": birth_sig,
                            "project": proj_label,
                            "operation": op_label,
                            "enqueued_at_utc": now_iso,
                            "heartbeat_utc": now_iso,
                        }
                    )
                    state["waiters"].sort(key=lambda x: int(x.get("ticket", 0)))

                reg_pids = _collect_registered_pids(state) | {my_pid}
                unmanaged = _check_unmanaged(reg_pids)

                head = state["waiters"][0] if state["waiters"] else None
                is_my_turn = (
                    state["holder"] is None
                    and head is not None
                    and int(head.get("ticket", -1)) == ticket
                    and int(head.get("pid", -1)) == my_pid
                    and not unmanaged
                )
                if is_my_turn:
                    my_entry = state["waiters"].pop(0)
                    state["holder"] = {
                        **my_entry,
                        "acquired_at_utc": now_iso,
                        "heartbeat_utc": now_iso,
                    }
                    acquired = True
                _save_queue_state(res_name, sdir, state)

            now_mono = time.monotonic()
            if not acquired and not quiet and (now_mono - last_status_log_t) >= 30.0:
                last_status_log_t = now_mono
                print(
                    f"  [AGVS-FIFO] Ticket #{ticket} on '{res_name}' ({proj_label}) still waiting politely "
                    f"({now_mono - t_start:.0f}s elapsed)...",
                    flush=True,
                )

        waited_s = round(max(0.0, time.monotonic() - t_start), 3)
        if not acquired_immediately and not quiet:
            print(
                f"  [AGVS-FIFO] Acquired '{res_name}' (ticket #{ticket}, waited {waited_s:.1f}s) "
                f"for '{proj_label}' ({op_label}).",
                flush=True,
            )

        with _PROCESS_LOCK:
            _LOCAL_HELD_DEPTH[key] = 1
            _LOCAL_HELD_TICKET[key] = ticket

        yield LeaseHandle(
            resource=res_name,
            ticket=ticket,
            pid=my_pid,
            project=proj_label,
            operation=op_label,
            waited_s=waited_s,
            reentrant=False,
        )
    finally:
        _stop_battery_wake_guard(wake_guard_proc)
        with _PROCESS_LOCK:
            _LOCAL_HELD_DEPTH.pop(key, None)
            _LOCAL_HELD_TICKET.pop(key, None)

        try:
            with _control_file_lock(res_name, sdir):
                state = _load_queue_state(res_name, sdir)
                holder = state.get("holder")
                if (
                    isinstance(holder, dict)
                    and int(holder.get("ticket", -1)) == ticket
                    and int(holder.get("pid", -1)) == my_pid
                ):
                    state["last_completed"] = {
                        "ticket": ticket,
                        "pid": my_pid,
                        "project": proj_label,
                        "operation": op_label,
                        "released_at_utc": _utc_iso(),
                    }
                    state["holder"] = None
                state["waiters"] = [
                    w
                    for w in state.get("waiters", [])
                    if not (int(w.get("ticket", -1)) == ticket and int(w.get("pid", -1)) == my_pid)
                ]
                _sweep_dead_entries(state, alive_fn=alive_fn)
                _save_queue_state(res_name, sdir, state)
        except Exception:
            pass


def is_other_chat_rendering_or_uploading(*, state_dir: Path | None = None) -> tuple[bool, str]:
    """
    Check whether another live chat/process currently holds or is running `gpu_render` or `network_upload`.
    Used by `build_project_timeline(open_gui=True)` so a background build never hijacks the live FilmCraft
    window while another chat is actively rendering or reviewing.
    """
    if semaphores_disabled(explicit_state_dir=state_dir):
        return (False, "")
    sdir = Path(state_dir).expanduser().resolve() if state_dir is not None else get_concurrency_dir(create=True)
    my_pid = os.getpid()
    ancestors = _get_ancestor_pids(my_pid)

    for res_name in ("gpu_render", "filmcraft_gui"):
        with _control_file_lock(res_name, sdir):
            state = _load_queue_state(res_name, sdir)
            _sweep_dead_entries(state)
            _save_queue_state(res_name, sdir, state)
            holder = state.get("holder")
            if isinstance(holder, dict):
                h_pid = int(holder.get("pid", 0) or 0)
                if h_pid not in ancestors:
                    return (
                        True,
                        f"{res_name} held by '{holder.get('project')}' ({holder.get('operation')}, PID {h_pid})",
                    )
            reg_pids = _collect_registered_pids(state) | {my_pid}
        unmanaged = detect_unmanaged_busy_processes(res_name, registered_pids=reg_pids)
        if unmanaged:
            u0 = unmanaged[0]
            return (True, f"active external {res_name} job '{u0['project']}' (PID {u0['pid']})")
    return (False, "")


def inspect_all_semaphores(*, state_dir: Path | None = None, sweep: bool = True) -> dict[str, Any]:
    """Return a clean live snapshot across all 5 cross-chat FIFO resource queues."""
    sdir = Path(state_dir).expanduser().resolve() if state_dir is not None else get_concurrency_dir(create=True)
    sdir.mkdir(parents=True, exist_ok=True)
    now = _utc_now()
    queues: dict[str, Any] = {}

    for res_name in KNOWN_RESOURCES:
        with _control_file_lock(res_name, sdir):
            state = _load_queue_state(res_name, sdir)
            evicted: list[str] = []
            if sweep:
                evicted = _sweep_dead_entries(state)
                if evicted:
                    _save_queue_state(res_name, sdir, state)
            reg_pids = _collect_registered_pids(state)
            holder = state.get("holder")
            if isinstance(holder, dict):
                acq_dt = _parse_utc_iso(holder.get("acquired_at_utc"))
                holder = {
                    **holder,
                    "held_seconds": round((now - acq_dt).total_seconds(), 1) if acq_dt else 0.0,
                }
            waiters_out = []
            for w in state.get("waiters") or []:
                enq_dt = _parse_utc_iso(w.get("enqueued_at_utc"))
                waiters_out.append(
                    {
                        **w,
                        "waiting_seconds": round((now - enq_dt).total_seconds(), 1) if enq_dt else 0.0,
                    }
                )
        unmanaged = detect_unmanaged_busy_processes(res_name, registered_pids=reg_pids)
        queues[res_name] = {
            "description": RESOURCE_DESCRIPTIONS.get(res_name, ""),
            "next_ticket": state.get("next_ticket", 1),
            "holder": holder,
            "waiters": waiters_out,
            "unmanaged_external": unmanaged,
            "last_completed": state.get("last_completed"),
            "evicted_stale": evicted,
        }
    return {
        "concurrency_dir": str(sdir),
        "checked_at_utc": _utc_iso(now),
        "queues": queues,
    }


def _print_human_status(snapshot: dict[str, Any]) -> None:
    print(f"AGVS Cross-Chat FIFO Semaphore Status ({snapshot['checked_at_utc']})")
    print(f"State dir: {snapshot['concurrency_dir']}\n")
    for res_name in KNOWN_RESOURCES:
        q = snapshot["queues"][res_name]
        holder = q["holder"]
        waiters = q["waiters"]
        unmanaged = q["unmanaged_external"]
        if holder:
            status_str = (
                f"BUSY -> ticket #{holder['ticket']} | {holder['project']} ({holder['operation']}) "
                f"| PID {holder['pid']} | {holder['held_seconds']:.1f}s"
            )
        elif unmanaged:
            u0 = unmanaged[0]
            status_str = f"BUSY (external) -> {u0['project']} | PID {u0['pid']}"
        else:
            status_str = "IDLE"
        print(f"  [{res_name:<18}] {status_str}")
        for idx, w in enumerate(waiters, start=1):
            print(
                f"      FIFO #{idx}: ticket #{w['ticket']} | {w['project']} ({w['operation']}) "
                f"| PID {w['pid']} | waiting {w['waiting_seconds']:.1f}s"
            )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agvs-semaphore",
        description="AGVS Cross-Chat Execution FIFO & Hardware/Upload Semaphore Coordinator",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_status = sub.add_parser("status", help="Inspect live FIFO holders, waiters, and external jobs")
    p_status.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_sweep = sub.add_parser("sweep", help="Evict any crashed/terminated PIDs across all queues")
    p_sweep.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_run = sub.add_parser("run", help="Execute a shell command inside a named cross-chat FIFO semaphore")
    p_run.add_argument("--resource", "-r", required=True, choices=KNOWN_RESOURCES, help="Semaphore queue name")
    p_run.add_argument("--project", "-p", default="cli", help="Project name for queue visibility")
    p_run.add_argument("--op", default="cli-command", help="Short operation label")
    p_run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Max wait timeout in seconds")
    p_run.add_argument("command", nargs=argparse.REMAINDER, help="Command to run (after `--`)")

    args = parser.parse_args(argv)
    cmd = args.cmd or "status"

    if cmd in ("status", "sweep"):
        snap = inspect_all_semaphores(sweep=True)
        if getattr(args, "json", False):
            print(json.dumps(snap, indent=2, ensure_ascii=False))
        else:
            _print_human_status(snap)
        return 0

    if cmd == "run":
        rem = list(args.command or [])
        if rem and rem[0] == "--":
            rem = rem[1:]
        if not rem:
            parser.error("Provide a command to execute after `--`, e.g. `agvs-semaphore run -r gpu_render -- ffmpeg ...`")
        with acquire_resource(
            args.resource,
            project=args.project,
            operation=args.op,
            timeout_s=args.timeout,
        ):
            proc = subprocess.run(rem, check=False)
            return int(proc.returncode)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
