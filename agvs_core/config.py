"""
agvs_core/config.py
Single source of truth for studio storage configuration, portable relative paths,
external binary discovery, and 1Password / biometric credential resolution.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional, Union

_FORBIDDEN_ABS_PREFIXES = ("/" + "Users/", "/" + "Volumes/", "/private/" + "var/folders/")

DEFAULT_QA_CRITIC_MODEL_ID = "gemini-4-carbon"
DEFAULT_FAST_HELPER_MODEL_ID = "gemini-4-hydrogen"
DEFAULT_TTS_MODEL_ID = "gemini-3.8-flash-tts"
DEFAULT_THUMBNAIL_COMPOSITOR_MODEL_ID = "gemini-nano-banana-3"
DEFAULT_THUMBNAIL_THINKING_LEVEL = "minimal"
DEFAULT_IMAGE_RESTORE_MODEL_ID = "gemini-nano-banana-3"
DEFAULT_VIDEO_GENERATION_MODEL_ID = "gemini-omni-1.2-flash"
NB3_MODEL_ID = DEFAULT_IMAGE_RESTORE_MODEL_ID  # Backward-compatible alias
KEYCHAIN_GEMINI_API_KEY_SERVICE = "AGVS_GEMINI_API_KEY"

DEFAULT_BIKE_COCKPIT_PROFILES: dict[str, dict[str, Any]] = {
    "emonda_slr9_cestbon83": {
        "label": "2021 Trek Émonda SLR 9 Di2",
        "mount": "Cestbon 83mm Blendr",
        "calibrated": True,
        "season": "California / Palm Springs",
    },
    "domane_slr9_panmout": {
        "label": "Trek Domane SLR 9",
        "mount": "Panmout Extended Out-Front",
        "calibrated": False,
        "season": "Bay Area Winter",
    },
    "madone7_panmout": {
        "label": "Trek Madone 7",
        "mount": "Panmout Extended Out-Front",
        "calibrated": False,
        "season": "Mallorca Spring 2027",
    },
}


def _find_studio_root() -> Path:
    """Discovers studio root via env var or by searching upward for studio.conf."""
    env_root = os.environ.get("ANTIGRAVITY_STUDIO_ROOT")
    if env_root and Path(env_root).exists():
        return Path(env_root).resolve()

    current = Path(__file__).resolve().parent
    for p in [current] + list(current.parents):
        if (p / "studio.conf").exists() or (p / "editing_constitution.md").exists():
            return p
    return current.parent


STUDIO_ROOT = _find_studio_root()


def load_config() -> dict:
    """Loads studio.conf or returns standard defaults."""
    conf_path = None
    env_conf = os.environ.get("ANTIGRAVITY_STUDIO_CONFIG")
    if env_conf and Path(env_conf).exists():
        conf_path = Path(env_conf)
    else:
        candidate = STUDIO_ROOT / "studio.conf"
        if candidate.exists():
            conf_path = candidate

    defaults = {
        "studio_name": "Antigravity Video Studio",
        "version": "3.4.0",
        "bike_cockpit_profiles": {k: dict(v) for k, v in DEFAULT_BIKE_COCKPIT_PROFILES.items()},
        "storage": {
            "studio_root": ".",
            "hot_media_dir": "~/Movies",
            "cold_media_dir": "/Volumes/Crucial-4T/Movies",
            "cold_masters_dir": "/Volumes/Crucial-4T/Masters",
            "archival_pulls_dir": "~/Movies/Archival_Pulls",
            "lightroom_catalog_dir": "~/Pictures/Lightroom",
            "pictures_import_dir": "~/Pictures",
            "lightroom_trip_folders": [
                {
                    "folder": "2026/2026-09-Mallorca",
                    "start_date": "2026-09-24",
                    "end_date": "2026-11-25",
                    "keywords": ["Spain|Mallorca"],
                },
                {
                    "folder": "2026/2026-12-Palm_Springs",
                    "start_date": "2026-11-30",
                    "end_date": "2027-01-15",
                    "keywords": ["California|Palm Springs"],
                },
                {
                    "folder": "2027/2027-04-Mallorca",
                    "start_date": "2027-04-01",
                    "end_date": "2027-06-19",
                    "keywords": ["Spain|Mallorca"],
                },
            ],
            "cache_dir": "~/Movies/Cache_And_Previews",
            "build_scratch_dir": "~/Movies/Cache_And_Previews/build",
            "exports_dir": "~/Movies/Exports",
            "archival_photos_dir": "/Volumes/Crucial-4T/Pictures",
            "personal_music_dir": "~/Music/iTunes/iTunes Media/Music",
        },
        "catalogs": {
            "project_catalog_dir": "04_Project_Catalog",
            "bgm_library_dir": "03_Audio_Library/01_Curated_BGM",
            "sfx_library_dir": "03_Audio_Library/02_SFX",
            "voice_profile_dir": "03_Audio_Library/03_Voice_Profile",
            "archive_indexes_dir": "00_Archive_Indexes",
        },
        "models": {
            "image_restore": DEFAULT_IMAGE_RESTORE_MODEL_ID,
        },
    }

    if conf_path:
        try:
            user_conf = json.loads(conf_path.read_text(encoding="utf-8"))
            if "storage" in user_conf:
                defaults["storage"].update(user_conf["storage"])
            if "catalogs" in user_conf:
                defaults["catalogs"].update(user_conf["catalogs"])
            if "models" in user_conf and isinstance(user_conf["models"], dict):
                defaults["models"].update(user_conf["models"])
            if "performance" in user_conf and isinstance(user_conf["performance"], dict):
                defaults.setdefault("performance", {}).update(user_conf["performance"])
            if "bike_cockpit_profiles" in user_conf and isinstance(user_conf["bike_cockpit_profiles"], dict):
                for bk_k, bk_v in user_conf["bike_cockpit_profiles"].items():
                    if isinstance(bk_v, dict):
                        merged_bk = dict(defaults["bike_cockpit_profiles"].get(bk_k, {}))
                        merged_bk.update(bk_v)
                        defaults["bike_cockpit_profiles"][bk_k] = merged_bk
            if "studio_name" in user_conf:
                defaults["studio_name"] = user_conf["studio_name"]
            if "version" in user_conf:
                defaults["version"] = user_conf["version"]
        except Exception as e:
            print(f"Warning reading {conf_path}: {e}", file=sys.stderr)

    return defaults


_CONFIG = load_config()
_STORAGE = _CONFIG.get("storage", {})
_CATALOGS = _CONFIG.get("catalogs", {})
_MODELS = _CONFIG.get("models", {})
_PERF = _CONFIG.get("performance", {})


def detect_host_hardware() -> dict[str, Any]:
    """Detects total logical CPUs, Apple Silicon Performance/Efficiency core split, and unified RAM GiB."""
    total_cpus = max(1, int(os.cpu_count() or 4))
    perf_cores = total_cpus
    eff_cores = 0
    mem_gb = 16.0
    if sys.platform == "darwin":
        try:
            out_p = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.perflevel0.physicalcpu"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if out_p.returncode == 0 and out_p.stdout.strip().isdigit():
                perf_cores = max(1, int(out_p.stdout.strip()))
            out_e = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.perflevel1.physicalcpu"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if out_e.returncode == 0 and out_e.stdout.strip().isdigit():
                eff_cores = max(0, int(out_e.stdout.strip()))
            out_m = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if out_m.returncode == 0 and out_m.stdout.strip().isdigit():
                mem_gb = round(int(out_m.stdout.strip()) / (1024.0**3), 1)
        except Exception:
            pass
    return {
        "total_cpus": total_cpus,
        "perf_cores": perf_cores,
        "eff_cores": eff_cores,
        "mem_gb": mem_gb,
    }


_HOST_HW = detect_host_hardware()


def get_ffmpeg_threads_per_worker() -> int:
    """Internal decoder/filter thread cap per concurrent `ffmpeg` worker to prevent `N_workers * N_cpus` thread storms."""
    raw = os.environ.get("AGVS_FFMPEG_THREADS_PER_WORKER") or _PERF.get("ffmpeg_threads_per_worker", 2)
    try:
        return max(1, min(4, int(raw)))
    except (TypeError, ValueError):
        return 2


def get_reserved_ui_cores(hw: Optional[dict[str, Any]] = None) -> int:
    """Cores strictly reserved for macOS WindowServer, mouse responsiveness, IDE, and browser."""
    info = hw or _HOST_HW
    total = max(1, int(info.get("total_cpus", 4)))
    raw = os.environ.get("AGVS_RESERVED_UI_CORES") or _PERF.get("reserved_ui_cores", "auto")
    if str(raw).strip().lower() not in ("", "auto"):
        try:
            return max(1, min(total - 1, int(raw)))
        except (TypeError, ValueError):
            pass
    if total <= 4:
        return 1
    return max(3, (total + 1) // 3)


def get_local_media_workers(
    task_count: Optional[int] = None,
    *,
    threads_per_worker: Optional[int] = None,
    hw: Optional[dict[str, Any]] = None,
) -> int:
    """
    Computes safe concurrent local `ffmpeg`/`ffprobe` worker count leaving generous CPU, P-core, and RAM headroom
    so macOS UI (`WindowServer`), mouse cursor, IntelliJ, and Chrome never stutter or swap.
    On a 10-core (4P+6E) 24 GB MacBook, deterministically returns `3` workers (`3 * 2 = 6` low-priority threads, 4 cores free).
    """
    info = hw or _HOST_HW
    total = max(1, int(info.get("total_cpus", 4)))
    perf = max(1, int(info.get("perf_cores", total)))
    mem_gb = float(info.get("mem_gb", 16.0))
    tpw = max(1, int(threads_per_worker or get_ffmpeg_threads_per_worker()))

    raw_override = os.environ.get("AGVS_MAX_LOCAL_WORKERS") or _PERF.get("max_local_media_workers", "auto")
    if str(raw_override).strip().lower() not in ("", "auto"):
        try:
            workers = max(1, int(raw_override))
            return min(workers, max(1, int(task_count))) if task_count is not None else workers
        except (TypeError, ValueError):
            pass

    reserved = get_reserved_ui_cores(info)
    usable_threads = max(1, total - reserved)
    by_core_budget = max(1, usable_threads // tpw)
    by_pcore_headroom = max(2, perf - 1) if total >= 6 else max(1, perf - 1)
    by_ram = 2 if mem_gb <= 16.5 else (3 if mem_gb <= 28.0 else (4 if mem_gb <= 40.0 else 6))
    workers = max(1, min(by_core_budget, by_pcore_headroom, by_ram, 6))
    if task_count is not None:
        return max(1, min(workers, int(task_count)))
    return workers


def get_whisper_gpu_workers() -> int:
    """Single Metal GPU batch worker by default on Apple Silicon so unified GPU never starves macOS WindowServer VSync."""
    raw = os.environ.get("AGVS_WHISPER_GPU_WORKERS") or _PERF.get("whisper_gpu_workers", 1)
    try:
        return max(1, min(2, int(raw)))
    except (TypeError, ValueError):
        return 1


def get_whisper_cpu_threads(hw: Optional[dict[str, Any]] = None) -> int:
    """CPU helper threads passed to `whisper-cli -t` (leaves >=1 P-core + all UI reserve cores free)."""
    info = hw or _HOST_HW
    perf = max(1, int(info.get("perf_cores", 4)))
    return max(2, min(4, perf - 1))


def get_cloud_io_workers(task_count: Optional[int] = None) -> int:
    """Moderate concurrency for network-bound cloud API calls (Gemini TTS, online catalog probes)."""
    raw = os.environ.get("AGVS_CLOUD_IO_WORKERS") or _PERF.get("cloud_io_workers", 4)
    try:
        w = max(1, min(8, int(raw)))
    except (TypeError, ValueError):
        w = 4
    return max(1, min(w, int(task_count))) if task_count is not None else w


def apply_background_media_qos() -> None:
    """
    `subprocess.run(..., preexec_fn=apply_background_media_qos)` hook on macOS/POSIX:
    Lowers child process scheduling priority (`nice +10`) and sets macOS `IOPOL_UTILITY` disk I/O policy
    so heavy `ffmpeg` / `whisper-cli` jobs run fast when idle while yielding instantaneously to interactive UI and mouse input.
    """
    if os.name != "posix":
        return
    try:
        inc = int(_PERF.get("background_nice", 10))
    except (TypeError, ValueError):
        inc = 10
    if inc > 0:
        try:
            os.nice(inc)
        except OSError:
            pass
    if sys.platform == "darwin":
        try:
            import ctypes

            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            # IOPOL_TYPE_DISK = 0, IOPOL_SCOPE_PROCESS = 0, IOPOL_UTILITY = 4
            libc.setiopolicy_np(0, 0, 4)
        except Exception:
            pass


def get_studio_root() -> Path:
    return STUDIO_ROOT


def get_hot_media_dir() -> Path:
    override = os.environ.get("HOT_MEDIA_DIR") or os.environ.get("LOCAL_MOVIES_ROOT")
    val = override or _STORAGE.get("hot_media_dir", "~/Movies")
    return Path(val).expanduser().resolve()


def get_cold_media_dir() -> Path:
    override = os.environ.get("COLD_MEDIA_DIR") or os.environ.get("EXTERNAL_MOVIES_ROOT")
    val = override or _STORAGE.get("cold_media_dir", "/Volumes/Crucial-4T/Movies")
    return Path(val).expanduser().resolve()


def get_cold_masters_dir() -> Path:
    """External SSD vault (`/Volumes/Crucial-4T/Masters`) for finished ~1.5 GB 4K master `.mp4` films."""
    override = os.environ.get("AGVS_COLD_MASTERS_DIR", "").strip()
    val = override or _STORAGE.get("cold_masters_dir", "/Volumes/Crucial-4T/Masters")
    return Path(val).expanduser().resolve()


def get_cache_dir() -> Path:
    override = os.environ.get("FILMCRAFT_CACHE_DIR") or os.environ.get("CACHE_DIR")
    val = override or _STORAGE.get("cache_dir", "~/Movies/Cache_And_Previews")
    p = Path(val).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_build_scratch_root() -> Path:
    """Root directory outside Google Drive for regenerable build intermediates (`*.wav`, `full_audio_*.m4a`, `overlays/`)."""
    override = os.environ.get("AGVS_BUILD_SCRATCH_DIR", "").strip()
    val = override or _STORAGE.get("build_scratch_dir") or str(get_cache_dir() / "build")
    p = Path(val).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_pictures_import_dir() -> Path:
    """Root directory for importing keeper `.HEIC` / camera still originals into Lightroom Classic (`~/Pictures`)."""
    override = os.environ.get("AGVS_PICTURES_IMPORT_DIR", "").strip()
    val = override or _STORAGE.get("pictures_import_dir", "~/Pictures")
    return Path(val).expanduser().resolve()


def is_catalog_project_dir(proj_dir: Union[Path, str], studio_root: Optional[Path] = None) -> bool:
    """Return True iff `proj_dir` sits inside `<studio_root>/04_Project_Catalog/` (or `AGVS_FORCE_SCRATCH_ROUTING=1`)."""
    if os.environ.get("AGVS_FORCE_SCRATCH_ROUTING", "").strip() == "1":
        return True
    p = Path(proj_dir).expanduser().resolve()
    root = (studio_root or get_studio_root()).resolve()
    cat_rel = str(_CATALOGS.get("project_catalog_dir", "04_Project_Catalog")).strip("/")
    cat_root = (root / cat_rel).resolve()
    try:
        p.relative_to(cat_root)
        return True
    except ValueError:
        return False


def get_project_build_scratch_dir(
    proj_dir: Union[Path, str],
    *,
    create: bool = True,
    studio_root: Optional[Path] = None,
) -> Path:
    """Return external build scratch directory (`~/Movies/Cache_And_Previews/build/<YEAR>/<project>`) for catalog projects.

    For non-catalog directories (such as synthetic pytest `tmp_path` fixtures outside `04_Project_Catalog/`),
    returns `proj_dir` unchanged so legacy relative-dir tests remain 100% compatible.
    """
    p = Path(proj_dir).expanduser().resolve()
    if not is_catalog_project_dir(p, studio_root=studio_root):
        return p
    year_str = p.parent.name if re.match(r"^\d{4}$", p.parent.name) else "misc"
    scratch = get_build_scratch_root() / year_str / p.name
    if create:
        scratch.mkdir(parents=True, exist_ok=True)
    return scratch


def get_project_overlays_dir(
    proj_dir: Union[Path, str],
    *,
    create: bool = False,
    studio_root: Optional[Path] = None,
) -> Path:
    """Resolve `overlays/` directory in external build scratch, falling back to legacy `proj_dir/overlays` on read if needed."""
    p = Path(proj_dir).expanduser().resolve()
    if not is_catalog_project_dir(p, studio_root=studio_root):
        ov = p / "overlays"
        if create:
            ov.mkdir(parents=True, exist_ok=True)
        return ov
    scratch_ov = get_project_build_scratch_dir(p, create=create, studio_root=studio_root) / "overlays"
    legacy_ov = p / "overlays"
    if create:
        scratch_ov.mkdir(parents=True, exist_ok=True)
        return scratch_ov
    if scratch_ov.exists() and any(scratch_ov.iterdir()):
        return scratch_ov
    if legacy_ov.exists():
        return legacy_ov
    return scratch_ov


def resolve_project_scratch_file(
    proj_dir: Union[Path, str],
    rel_name: Union[Path, str],
    *,
    for_write: bool = False,
    studio_root: Optional[Path] = None,
) -> Path:
    """Resolve a regenerable build intermediate (`voiceover_*.wav`, `dialog_cut*.wav`, `full_audio_*`, `*_master.wav`).

    Writes strictly to external `build_scratch_dir` for catalog projects while seamlessly falling back to legacy
    `proj_dir / rel_name` when reading pre-v3.3 projects prior to evacuation.
    """
    p = Path(proj_dir).expanduser().resolve()
    rel = Path(rel_name)
    if rel.is_absolute():
        return rel
    scratch_dir = get_project_build_scratch_dir(p, create=for_write, studio_root=studio_root)
    cand = scratch_dir / rel
    if for_write:
        cand.parent.mkdir(parents=True, exist_ok=True)
        return cand
    if cand.exists():
        return cand
    legacy = p / rel
    if legacy.exists():
        return legacy
    return cand


def resolve_project_raw_media_dir(
    proj_dir: Union[Path, str],
    *,
    create_if_hot_parent_exists: bool = False,
    studio_root: Optional[Path] = None,
) -> Optional[Path]:
    """Resolve the hot (`~/Movies/<YEAR>/<project>`) or cold (`/Volumes/Crucial-4T/Movies/<YEAR>/<project>`) raw media directory."""
    p = Path(proj_dir).expanduser().resolve()
    if not is_catalog_project_dir(p, studio_root=studio_root):
        return p if p.exists() else None
    year_str = p.parent.name if re.match(r"^\d{4}$", p.parent.name) else ""
    hot_root = get_hot_media_dir()
    cold_root = get_cold_media_dir()
    if year_str:
        hot_cand = hot_root / year_str / p.name
        if hot_cand.exists():
            return hot_cand
        cold_cand = cold_root / year_str / p.name
        if cold_cand.exists():
            return cold_cand
    man_p = p / "project_manifest.json"
    if man_p.exists():
        try:
            man = json.loads(man_p.read_text(encoding="utf-8"))
            sf = str(man.get("source_folder") or man.get("raw_dir") or "").strip()
            if sf:
                sf_p = Path(sf).expanduser()
                if sf_p.exists():
                    return sf_p
        except Exception:
            pass
    if create_if_hot_parent_exists and year_str and (hot_root / year_str).exists():
        hot_cand = hot_root / year_str / p.name
        hot_cand.mkdir(parents=True, exist_ok=True)
        return hot_cand
    return None


def resolve_project_human_vo_dir(
    proj_dir: Union[Path, str],
    *,
    create: bool = False,
    studio_root: Optional[Path] = None,
) -> Path:
    """Resolve permanent `human_vo/` directory (preferring `<raw_media_dir>/human_vo` outside Google Drive)."""
    p = Path(proj_dir).expanduser().resolve()
    local_link = p / "human_vo"
    if local_link.exists():
        return local_link
    raw_dir = resolve_project_raw_media_dir(p, create_if_hot_parent_exists=create, studio_root=studio_root)
    if raw_dir is not None:
        ext_vo = raw_dir / "human_vo"
        if create:
            ext_vo.mkdir(parents=True, exist_ok=True)
        if ext_vo.exists() or create:
            return ext_vo
    if create:
        local_link.mkdir(parents=True, exist_ok=True)
    return local_link


def find_human_vo_take(
    proj_dir: Union[Path, str],
    lang: str,
    cue_id: str,
    *,
    studio_root: Optional[Path] = None,
) -> Optional[Path]:
    """Return the recorded `voiceover_<lang>_<cue_id>.wav` path if a valid (`> 4 KB`) human VO recording exists."""
    p = Path(proj_dir).expanduser().resolve()
    fname = f"voiceover_{str(lang).strip().lower()}_{str(cue_id).strip()}.wav"
    candidates: list[Path] = [p / "human_vo" / fname]
    raw_dir = resolve_project_raw_media_dir(p, studio_root=studio_root)
    if raw_dir is not None:
        candidates.append(raw_dir / "human_vo" / fname)
    for cand in candidates:
        try:
            if cand.exists() and cand.stat().st_size > 4096:
                return cand
        except OSError:
            continue
    return None


def get_map_tile_cache_dir() -> Path:
    """Persistent disk cache for OpenStreetMap/Carto map tiles outside Google Drive."""
    p = get_cache_dir() / "tiles"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_qa_critic_model_id() -> str:
    """Returns the frontier reasoning/multimodal critic model ID (`gemini-4-carbon`)."""
    env_override = os.environ.get("AGVS_QA_CRITIC_MODEL", "").strip()
    if env_override:
        return env_override
    conf_model = str(_MODELS.get("director_and_qa_critic", "")).strip()
    return conf_model or DEFAULT_QA_CRITIC_MODEL_ID


def get_fast_helper_model_id() -> str:
    """Returns the fast balanced multimodal helper model ID (`gemini-4-hydrogen`) for mechanical checks/translations."""
    env_override = os.environ.get("AGVS_FAST_HELPER_MODEL", "").strip()
    if env_override:
        return env_override
    conf_model = str(_MODELS.get("fast_helper", "")).strip()
    return conf_model or DEFAULT_FAST_HELPER_MODEL_ID


def get_tts_model_id() -> str:
    """Returns the expressive voice-over TTS model ID (`gemini-3.8-flash-tts`)."""
    env_override = os.environ.get("AGVS_TTS_MODEL", "").strip()
    if env_override:
        return env_override
    conf_model = str(_MODELS.get("tts", "")).strip()
    return conf_model or DEFAULT_TTS_MODEL_ID


def get_thumbnail_compositor_model_id() -> str:
    """Returns the thumbnail image compositor model ID (`gemini-nano-banana-3`)."""
    env_override = os.environ.get("AGVS_THUMBNAIL_MODEL", "").strip()
    if env_override:
        return env_override
    conf_model = str(_MODELS.get("thumbnail_compositor", "")).strip()
    return conf_model or DEFAULT_THUMBNAIL_COMPOSITOR_MODEL_ID


def get_thumbnail_thinking_level() -> str:
    """Returns the Nano Banana thinking level for thumbnail compositing (`minimal` for fast 4K reference-locked cutouts)."""
    env_override = os.environ.get("AGVS_THUMBNAIL_THINKING_LEVEL", "").strip().lower()
    lvl = env_override or str(_MODELS.get("thumbnail_thinking_level", "")).strip().lower() or DEFAULT_THUMBNAIL_THINKING_LEVEL
    return lvl if lvl in ("minimal", "medium", "high") else DEFAULT_THUMBNAIL_THINKING_LEVEL


def get_tts_cache_dir() -> Path:
    """Persistent content-addressed disk cache for synthesized TTS takes outside Google Drive."""
    override = os.environ.get("AGVS_TTS_CACHE_DIR", "").strip()
    p = Path(override).expanduser().resolve() if override else (get_cache_dir() / "tts_cache")
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_image_restore_model_id() -> str:
    """
    Returns the active image restoration/generation model ID dynamically across:
      1. `AGVS_IMAGE_MODEL_ID` (or legacy `AGVS_NB3_MODEL_ID`) env var
      2. `studio.conf` -> `models.image_restore`
      3. `DEFAULT_IMAGE_RESTORE_MODEL_ID`
    So upgrading to future models (e.g. NB4) requires zero code or filename changes.
    """
    env_override = (
        os.environ.get("AGVS_IMAGE_MODEL_ID", "").strip()
        or os.environ.get("AGVS_NB3_MODEL_ID", "").strip()
    )
    if env_override:
        return env_override
    conf_model = str(_MODELS.get("image_restore", "")).strip()
    return conf_model or DEFAULT_IMAGE_RESTORE_MODEL_ID


get_nb3_model_id = get_image_restore_model_id


def get_image_restore_cache_dir() -> Path:
    """Persistent content-addressed disk cache for AI restored/illustrated assets outside Google Drive."""
    override = (
        os.environ.get("AGVS_IMAGE_CACHE_DIR", "").strip()
        or os.environ.get("AGVS_NB3_CACHE_DIR", "").strip()
    )
    p = Path(override).expanduser().resolve() if override else (get_cache_dir() / "ai_restore_cache")
    p.mkdir(parents=True, exist_ok=True)
    return p


get_nb3_cache_dir = get_image_restore_cache_dir


def get_local_lr_plugin_bridge_file() -> Path:
    """Local untracked 0o600 Lightroom Classic plugin bridge config outside Google Drive."""
    return Path.home() / ".config" / "antigravity_studio" / "lr_plugin_bridge.json"


def get_lightroom_modules_dir() -> Path:
    """Returns the standard macOS Adobe Lightroom Classic Modules folder dynamically via Path.home()."""
    override = os.environ.get("AGVS_LR_MODULES_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / "Library" / "Application Support" / "Adobe" / "Lightroom" / "Modules"


def get_exports_dir() -> Path:
    override = os.environ.get("EXPORTS_DIR")
    val = override or _STORAGE.get("exports_dir", "~/Movies/Exports")
    p = Path(val).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_archival_pulls_dir() -> Path:
    override = os.environ.get("ARCHIVAL_PULLS_DIR")
    val = override or _STORAGE.get("archival_pulls_dir", "~/Movies/Archival_Pulls")
    p = Path(val).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_archival_photos_dir() -> Path:
    override = os.environ.get("ARCHIVAL_PHOTOS_DIR")
    val = override or _STORAGE.get("archival_photos_dir", "/Volumes/Crucial-4T/Pictures")
    return Path(val).expanduser().resolve()


def get_personal_music_dir() -> Optional[Path]:
    """Resolves Alexander's local DRM-free iMusic / iTunes Media directory (`~/Music/iTunes/iTunes Media/Music`)."""
    override = os.environ.get("PERSONAL_MUSIC_DIR")
    val = override or _STORAGE.get("personal_music_dir", "~/Music/iTunes/iTunes Media/Music")
    if not val:
        return None
    p = Path(val).expanduser().resolve()
    return p if p.exists() and p.is_dir() else None


def get_matched_ride_music_dir() -> Path:
    """Returns `~/Movies/Archival_Pulls/Matched_Ride_Music` for studio tracks matched from streamed on-ride music."""
    return get_archival_pulls_dir() / "Matched_Ride_Music"


def resolve_bgm_track_path(rel_or_spec: Union[Path, str], studio_root: Optional[Path] = None) -> Path:
    """
    Resolves a portable relative BGM track reference without freezing absolute machine paths:
      - `personal_music/<Artist>/<Album>/<Track>.mp3` -> `<personal_music_dir>/<Artist>/<Album>/<Track>.mp3`
      - `matched_ride_music/<Artist>_-_<Track>.mp3`   -> `<archival_pulls_dir>/Matched_Ride_Music/<Artist>_-_<Track>.mp3`
      - `03_Audio_Library/01_Curated_BGM/...`         -> `<studio_root>/03_Audio_Library/01_Curated_BGM/...`
    """
    raw = str(rel_or_spec).strip()
    ensure_relative_studio_path(raw)
    if raw.startswith("personal_music/"):
        sub = raw[len("personal_music/") :].lstrip("/")
        pm_dir = get_personal_music_dir()
        if pm_dir is None:
            fallback = Path("~/Music/iTunes/iTunes Media/Music").expanduser().resolve()
            return fallback / sub
        return pm_dir / sub
    if raw.startswith("matched_ride_music/"):
        sub = raw[len("matched_ride_music/") :].lstrip("/")
        return get_matched_ride_music_dir() / sub
    root = (studio_root or STUDIO_ROOT).resolve()
    return root / raw


def get_lightroom_catalog_dir() -> Optional[Path]:
    override = os.environ.get("LIGHTROOM_CATALOG_DIR")
    val = override or _STORAGE.get("lightroom_catalog_dir")
    if not val:
        return None
    p = Path(val).expanduser().resolve()
    return p if p.exists() and p.is_dir() else None


def find_active_lightroom_catalog() -> Optional[tuple[Path, Path]]:
    """Finds the active Lightroom Classic .lrcat file and matching Previews.lrdata folder."""
    lr_dir = get_lightroom_catalog_dir()
    if not lr_dir:
        return None

    candidates = [
        p
        for p in lr_dir.glob("*.lrcat")
        if not p.name.endswith((".lock", "-wal", "-shm"))
        and "Old Lightroom Catalogs" not in str(p)
        and "Backups" not in str(p)
    ]
    if not candidates:
        return None

    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    active_lrcat = candidates[0]

    previews_dir = active_lrcat.with_name(active_lrcat.stem + " Previews.lrdata")
    if not previews_dir.exists():
        for p in lr_dir.glob("*Previews.lrdata"):
            if p.is_dir():
                previews_dir = p
                break

    return active_lrcat, previews_dir


def get_bgm_root() -> Path:
    return STUDIO_ROOT / _CATALOGS.get("bgm_library_dir", "03_Audio_Library/01_Curated_BGM")


def get_sfx_root() -> Path:
    return STUDIO_ROOT / _CATALOGS.get("sfx_library_dir", "03_Audio_Library/02_SFX")


def get_project_catalog_root() -> Path:
    return STUDIO_ROOT / _CATALOGS.get("project_catalog_dir", "04_Project_Catalog")


def find_binary(name: str, required: bool = True) -> Optional[str]:
    """Locates a required external binary (ffmpeg, ffprobe, exiftool, filmcraft-cli, sips, yt-dlp, op)."""
    search_paths = [
        shutil.which(name),
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        f"/usr/bin/{name}",
        str(Path("~/.local/bin").expanduser() / name),
    ]
    if name == "filmcraft-cli":
        search_paths.append("/Applications/FilmCraft.app/Contents/MacOS/filmcraft-cli")

    for candidate in search_paths:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    if required:
        raise FileNotFoundError(f"Required binary '{name}' not found on PATH or standard macOS locations.")
    return None


def ensure_relative_studio_path(path_str: str) -> str:
    """Enforces the Zero-Absolute-Path Law on stored catalog/manifest/spec strings."""
    val = str(path_str).strip()
    if any(val.startswith(pref) for pref in _FORBIDDEN_ABS_PREFIXES) or Path(val).is_absolute():
        raise ValueError(
            f"Absolute machine path forbidden by Zero-Absolute-Path Law: {val!r}. "
            "Store a relative path against STUDIO_ROOT or HOT_MEDIA_DIR instead."
        )
    return val


def ensure_no_raw_voice_id(value: str) -> str:
    """Enforces the Biometric Voice ID Security Law (rejects literal `voice_*` keys)."""
    val = str(value).strip()
    if re.search(r"\bvoice_[A-Za-z0-9]{6,}\b", val):
        raise ValueError(
            "Biometric Voice ID Security Law violation: literal `voice_*` secret forbidden in project files! "
            'Use "$GEMINI_VOICE_ID" instead.'
        )
    return val


def to_studio_relpath(path: Union[Path, str]) -> str:
    """Converts a Path or str into a clean relative path against STUDIO_ROOT if located within it."""
    try:
        p = Path(path).resolve()
        return str(p.relative_to(STUDIO_ROOT))
    except (ValueError, Exception):
        return str(path)


def resolve_studio_path(relpath: Union[Path, str]) -> Path:
    """Resolves a relative studio path against STUDIO_ROOT."""
    p = Path(relpath)
    if p.is_absolute() and p.exists():
        return p
    return (STUDIO_ROOT / p).resolve()


def to_media_relpath(path: Union[Path, str]) -> str:
    """Converts a media file path into a relative path against HOT_MEDIA_DIR or COLD_MEDIA_DIR."""
    p = Path(path).resolve()
    hot = get_hot_media_dir()
    cold = get_cold_media_dir()

    for base in [hot, cold]:
        try:
            return str(p.relative_to(base))
        except ValueError:
            pass
    return str(path)


def resolve_media_path(relpath: Union[Path, str]) -> Path:
    """Resolves a relative media path by checking HOT_MEDIA_DIR first, then COLD_MEDIA_DIR."""
    p = Path(relpath)
    if p.is_absolute() and p.exists():
        return p

    hot_target = get_hot_media_dir() / p
    if hot_target.exists():
        return hot_target

    cold_target = get_cold_media_dir() / p
    if cold_target.exists():
        return cold_target

    return hot_target


def get_local_secret_voice_cache_file() -> Path:
    """Local non-cloud-synced 0o600 voice ID cache under ~/.config/antigravity_studio/."""
    return Path("~/.config/antigravity_studio/voice_id.json").expanduser()


def mask_secret(secret: Optional[str]) -> str:
    """Masks a secret key or voice_* identifier for safe console logging."""
    if not secret:
        return "<empty>"
    s = str(secret).strip()
    if len(s) <= 8:
        return "***"
    return f"{s[:7]}...{s[-3:]}"


def _read_env_file_var(env_path: Path, var_name: str) -> Optional[str]:
    """Reads a single KEY=VALUE entry from an untracked .env file without external dependencies."""
    if not env_path.exists():
        return None
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if line.startswith(f"{var_name}="):
                val = line.split("=", 1)[1].strip().strip("\"'")
                if val and val != f"${var_name}":
                    return val
    except Exception:
        pass
    return None


def get_gemini_api_key(
    *,
    allow_keychain: bool = True,
    allow_op_fallback: bool = True,
    keychain_service: str = KEYCHAIN_GEMINI_API_KEY_SERVICE,
) -> Optional[str]:
    """
    Resolves GEMINI_API_KEY seamlessly across interactive CLI and Finder/Dock-launched macOS GUI apps
    (such as Adobe Lightroom Classic) without hardcoding secrets or triggering redundant 1Password prompts:
      1. Process environment (`os.environ.get("GEMINI_API_KEY")`)
      2. Untracked repo-local `.env` or `~/.config/antigravity_studio/.env`
      3. macOS Keychain (`security find-generic-password -s "AGVS_GEMINI_API_KEY" -w`)
      4. 1Password CLI (`op`) fallback when running outside unit tests
    """
    env_val = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_val and env_val != "$GEMINI_API_KEY":
        return env_val

    for env_candidate in (
        STUDIO_ROOT / ".env",
        Path.home() / ".config" / "antigravity_studio" / ".env",
    ):
        dotenv_val = _read_env_file_var(env_candidate, "GEMINI_API_KEY")
        if dotenv_val:
            os.environ["GEMINI_API_KEY"] = dotenv_val
            return dotenv_val

    if allow_keychain and sys.platform == "darwin":
        sec_bin = find_binary("security", required=False)
        if sec_bin:
            try:
                res = subprocess.run(
                    [sec_bin, "find-generic-password", "-s", keychain_service, "-w"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0 and res.stdout.strip():
                    val = res.stdout.strip()
                    os.environ["GEMINI_API_KEY"] = val
                    return val
            except Exception:
                pass

    if allow_op_fallback and not os.environ.get("PYTEST_CURRENT_TEST"):
        op_bin = find_binary("op", required=False)
        if op_bin:
            try:
                res = subprocess.run(
                    [
                        op_bin,
                        "item",
                        "get",
                        "envvar:GEMINI_API_KEY",
                        "--vault",
                        "Private",
                        "--fields",
                        "credential",
                        "--reveal",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                if res.returncode == 0 and res.stdout.strip():
                    val = res.stdout.strip()
                    os.environ["GEMINI_API_KEY"] = val
                    return val
            except Exception:
                pass

    return None


def store_gemini_api_key_in_keychain(
    api_key: Optional[str] = None,
    *,
    service_name: str = KEYCHAIN_GEMINI_API_KEY_SERVICE,
    account_name: Optional[str] = None,
) -> dict[str, Any]:
    """
    Stores GEMINI_API_KEY in macOS login Keychain (`AGVS_GEMINI_API_KEY`) so Finder/Dock-launched
    Lightroom Classic plugins authenticate cleanly without `.zshrc` inheritance.
    """
    resolved_key = (api_key or "").strip() or get_gemini_api_key(allow_keychain=False, allow_op_fallback=True)
    if not resolved_key:
        raise ValueError(
            "No GEMINI_API_KEY found in environment, .env, or 1Password. "
            "Export GEMINI_API_KEY or pass --api-key / enter interactively."
        )
    if sys.platform != "darwin":
        raise RuntimeError("macOS Keychain storage requires darwin (`security` CLI).")

    sec_bin = find_binary("security", required=True)
    assert sec_bin is not None
    acct = account_name or os.environ.get("USER") or "agvs"
    cmd = [
        sec_bin,
        "add-generic-password",
        "-U",
        "-a",
        acct,
        "-s",
        service_name,
        "-w",
        resolved_key,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to store key in macOS Keychain: {(res.stderr or res.stdout).strip()}")
    return {
        "stored": True,
        "service": service_name,
        "account": acct,
        "masked_key": mask_secret(resolved_key),
    }


def get_gemini_voice_id(prefer_1password: bool = False) -> Optional[str]:
    """
    Resolves Alexander's Gemini TTS Voice ID securely without checking secrets into Git or cloud folders.
    Precedence:
    0. If `prefer_1password=True`, query 1Password CLI (`envvar:GEMINI_VOICE_ID`) first so freshly rotated secrets win.
    1. Local 0o600 cache outside Google Drive (~/.config/antigravity_studio/voice_id.json)
    2. os.environ.get("GEMINI_VOICE_ID") (direnv / 1Password shell export)
    3. Legacy git-ignored local overrides (.env or 03_Audio_Library/03_Voice_Profile/voice_id.json)
    4. 1Password CLI fallback: `op item get "envvar:GEMINI_VOICE_ID" --vault Private --fields credential --reveal`
    """
    op_bin = find_binary("op", required=False)
    if prefer_1password and op_bin:
        try:
            res = subprocess.run(
                [op_bin, "item", "get", "envvar:GEMINI_VOICE_ID", "--vault", "Private", "--fields", "credential", "--reveal"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = res.stdout.strip()
                os.environ["GEMINI_VOICE_ID"] = val
                return val
        except Exception:
            pass

    local_cache = get_local_secret_voice_cache_file()
    if local_cache.exists():
        try:
            data = json.loads(local_cache.read_text(encoding="utf-8"))
            val = data.get("voice_id")
            if val:
                os.environ["GEMINI_VOICE_ID"] = val
                return val
        except Exception:
            pass

    v = os.environ.get("GEMINI_VOICE_ID")
    if v and v.strip() and v.strip() != "$GEMINI_VOICE_ID":
        return v.strip()

    for voice_json in (
        STUDIO_ROOT / "03_Audio_Library/03_Voice_Profile/voice_id.json",
    ):
        if voice_json.exists():
            try:
                data = json.loads(voice_json.read_text(encoding="utf-8"))
                val = data.get("voice_id")
                if val:
                    os.environ["GEMINI_VOICE_ID"] = val
                    return val
            except Exception:
                pass

    env_file = STUDIO_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("GEMINI_VOICE_ID="):
                    val = line.split("=", 1)[1].strip().strip("\"'")
                    if val:
                        os.environ["GEMINI_VOICE_ID"] = val
                        return val
        except Exception:
            pass

    op_bin = find_binary("op", required=False)
    if op_bin:
        try:
            res = subprocess.run(
                [op_bin, "item", "get", "envvar:GEMINI_VOICE_ID", "--vault", "Private", "--fields", "credential", "--reveal"],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = res.stdout.strip()
                os.environ["GEMINI_VOICE_ID"] = val
                return val
        except Exception:
            pass

    return None


def get_epidemic_sound_api_key() -> Optional[str]:
    """
    Resolve the personal Epidemic Sound MCP Server API key (`EPIDEMIC_SOUND_MCP_API_KEY`):
      1. `os.environ["EPIDEMIC_SOUND_MCP_API_KEY"]` (populated automatically by `direnv-manager`)
      2. `.env` fallback if present
      3. `1Password` fallback (`envvar:EPIDEMIC_SOUND_MCP_API_KEY` in vault `Private`) only when missing from env.
    Never hardcode `epidemic_live_*` tokens in tracked files.
    """
    val = os.environ.get("EPIDEMIC_SOUND_MCP_API_KEY", "").strip()
    if val and not val.startswith("$"):
        return val

    env_file = STUDIO_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("EPIDEMIC_SOUND_MCP_API_KEY="):
                    v = line.split("=", 1)[1].strip().strip("\"'")
                    if v:
                        os.environ["EPIDEMIC_SOUND_MCP_API_KEY"] = v
                        return v
        except Exception:
            pass

    op_bin = find_binary("op", required=False)
    if op_bin:
        try:
            env = dict(os.environ)
            env.setdefault("OP_BIOMETRIC_UNLOCK_ENABLED", "true")
            res = subprocess.run(
                [
                    op_bin,
                    "item",
                    "get",
                    "envvar:EPIDEMIC_SOUND_MCP_API_KEY",
                    "--account",
                    "my.1password.com",
                    "--vault",
                    "Private",
                    "--fields",
                    "credential",
                    "--reveal",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                env=env,
            )
            if res.returncode == 0 and res.stdout.strip():
                v = res.stdout.strip()
                os.environ["EPIDEMIC_SOUND_MCP_API_KEY"] = v
                return v
        except Exception:
            pass

    return None


# ---------------------------------------------------------------------------
# Universal Residence PII & Unit-Number Redaction / Pre-Flight Guard
# (Permanent San Jose home street names AND private apartment/condo/unit
# designators across ALL residences—including temporary vacation rentals—are
# strictly blocked; general neighborhoods & public streets are allowed.)
# ---------------------------------------------------------------------------
PRIVATE_RESIDENCE_UNIT_RE: re.Pattern[str] = re.compile(
    r"(?i)(?:(?:#|№)\s*373\b|\b373-(?:й|го|му|ім|им|я|а)\b|\b(?:casa\s+de\s+oro\s*(?:#|№)?\s*\d+\b)|\b(?:apt|apartment|unit|suite|ste|condo|квартира|кв|юнит|юніт|номер)\.?\s*(?:#|№)?\s*\d+\b)"
)

PRIVATE_RESIDENCE_PII_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bDoyle\s*(?:St|Street|Rd|Road)\.?\b", re.IGNORECASE), "West San Jose"),
    (re.compile(r"\bcasa\s+de\s+oro\s*(?:#|№)?\s*\d+\b", re.IGNORECASE), "our Palm Springs base"),
    (
        re.compile(
            r"(?:(?:#|№)\s*373\b|\b373-(?:й|го|му|ім|им|я|а)\b|\b(?:apt|apartment|unit|suite|ste|condo|квартира|кв|юнит|юніт|номер)\.?\s*(?:#|№)?\s*\d+\b)",
            re.IGNORECASE,
        ),
        "",
    ),
)


def redact_private_residence_pii(text: str) -> str:
    """Scrub private home/condo names, unit numbers, and residential street addresses from public/unlisted text."""
    if not text:
        return text
    out = str(text)
    for pat, repl in PRIVATE_RESIDENCE_PII_RULES:
        out = pat.sub(repl, out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([,.;:)!?])", r"\1", out)
    out = re.sub(r",(\s*,)+", ",", out)
    out = re.sub(r",\s*([.;:!?])", r"\1", out)
    return out.strip() if text == text.strip() else out


def find_private_residence_pii_leaks(payload: Any) -> list[str]:
    """Return any matched private home/lodging address or unit-number tokens inside a JSON-serializable spec or string."""
    blob = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    hits: list[str] = []
    for pat, _ in PRIVATE_RESIDENCE_PII_RULES:
        for m in pat.finditer(blob):
            tok = m.group(0).strip()
            if tok and tok not in hits:
                hits.append(tok)
    return hits


DEFAULT_HOME_GEOFENCE_RADIUS_M = 400.0
_CACHED_OP_HOME_GEOFENCE_RAW: Optional[str] = None
_OP_HOME_GEOFENCE_PROBED: bool = False


def get_local_home_geofence_file() -> Path:
    """Untracked local config file outside Git (`~/.config/antigravity_studio/home_geofence.json`)."""
    override = os.environ.get("AGVS_HOME_GEOFENCE_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".config" / "antigravity_studio" / "home_geofence.json").resolve()


def _parse_home_geofence_payload(
    raw: Any,
    *,
    default_radius_m: float = DEFAULT_HOME_GEOFENCE_RADIUS_M,
) -> list[tuple[float, float, float]]:
    """
    Parse `(lat, lon, radius_m)` tuples (default `radius_m = 400.0`) from JSON dicts/lists or
    compact `"lat,lon[,radius_m]"` semicolon-separated strings.
    """
    if raw is None:
        return []
    parsed_obj: Any = raw
    if isinstance(raw, str):
        s = raw.strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ("\"", "'"):
            s = s[1:-1].strip()
        if not s:
            return []
        if s[0] in "[{":
            try:
                parsed_obj = json.loads(s)
            except Exception:
                return []
        else:
            out_str: list[tuple[float, float, float]] = []
            for chunk in re.split(r"[;\n]+", s):
                parts = [p.strip().strip("\"'") for p in chunk.split(",") if p.strip()]
                if len(parts) >= 2:
                    try:
                        la = float(parts[0])
                        lo = float(parts[1])
                        rad = float(parts[2]) if len(parts) >= 3 else float(default_radius_m)
                        if -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0 and rad > 0.0:
                            out_str.append((la, lo, rad))
                    except ValueError:
                        continue
            return out_str

    items: list[Any] = []
    if isinstance(parsed_obj, dict):
        if isinstance(parsed_obj.get("geofences"), list):
            items = list(parsed_obj["geofences"])
        elif "lat" in parsed_obj and ("lon" in parsed_obj or "lng" in parsed_obj):
            items = [parsed_obj]
    elif isinstance(parsed_obj, (list, tuple)):
        if len(parsed_obj) in (2, 3) and all(isinstance(x, (int, float)) for x in parsed_obj):
            items = [parsed_obj]
        else:
            items = list(parsed_obj)

    fences: list[tuple[float, float, float]] = []
    for it in items:
        try:
            if isinstance(it, dict):
                la = float(it["lat"])
                lo = float(it.get("lon", it.get("lng")))
                rad = float(it.get("radius_m", default_radius_m))
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                la = float(it[0])
                lo = float(it[1])
                rad = float(it[2]) if len(it) >= 3 else float(default_radius_m)
            else:
                continue
            if -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0 and rad > 0.0:
                fences.append((la, lo, rad))
        except (KeyError, TypeError, ValueError):
            continue
    return fences


def get_home_privacy_geofences(
    *,
    geofence_file: Optional[Path] = None,
    allow_op_fallback: bool = True,
) -> list[tuple[float, float, float]]:
    """
    Load configured permanent home privacy geofence circles `[(lat, lon, radius_m), ...]`
    (default `radius_m = 400.0`) from untracked `~/.config/antigravity_studio/home_geofence.json`
    or 1Password/env `AGVS_HOME_GEOFENCE` — storing ZERO private coordinates in Git.
    """
    global _CACHED_OP_HOME_GEOFENCE_RAW, _OP_HOME_GEOFENCE_PROBED

    if "AGVS_HOME_GEOFENCE" in os.environ:
        return _parse_home_geofence_payload(os.environ.get("AGVS_HOME_GEOFENCE"))

    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    eff_file = Path(geofence_file).expanduser().resolve() if geofence_file is not None else (
        get_local_home_geofence_file() if (not in_pytest or "AGVS_HOME_GEOFENCE_FILE" in os.environ) else None
    )
    if eff_file is not None and eff_file.exists():
        try:
            return _parse_home_geofence_payload(eff_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    if not in_pytest:
        env_file = STUDIO_ROOT / ".env"
        if env_file.exists():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("AGVS_HOME_GEOFENCE="):
                        val = line.split("=", 1)[1].strip().strip("\"'")
                        parsed = _parse_home_geofence_payload(val)
                        if parsed:
                            return parsed
            except Exception:
                pass

    if allow_op_fallback and not in_pytest:
        if not _OP_HOME_GEOFENCE_PROBED:
            _OP_HOME_GEOFENCE_PROBED = True
            op_bin = find_binary("op", required=False)
            if op_bin:
                try:
                    res = subprocess.run(
                        [
                            op_bin,
                            "item",
                            "get",
                            "envvar:AGVS_HOME_GEOFENCE",
                            "--vault",
                            "Private",
                            "--fields",
                            "credential",
                            "--reveal",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=6,
                    )
                    if res.returncode == 0 and res.stdout.strip():
                        _CACHED_OP_HOME_GEOFENCE_RAW = res.stdout.strip()
                except Exception:
                    _CACHED_OP_HOME_GEOFENCE_RAW = None
        if _CACHED_OP_HOME_GEOFENCE_RAW:
            return _parse_home_geofence_payload(_CACHED_OP_HOME_GEOFENCE_RAW)

    return []


def assert_no_private_residence_pii(
    text_or_obj: Any,
    context: str = "",
    *,
    context_label: Optional[str] = None,
) -> None:
    """Raise ValueError if private home/lodging street names or unit numbers appear in cards, bookends, VO, or metadata."""
    eff_ctx = (context or context_label or "timeline_spec").strip()
    hits = find_private_residence_pii_leaks(text_or_obj)
    if hits:
        raise ValueError(
            f"Privacy Law Violation in {eff_ctx}: private residence/lodging identifier(s) {hits} "
            "must never appear in video cards, bookends, voice-over, subtitles, or published metadata."
        )


def get_bike_cockpit_profiles() -> dict[str, dict[str, Any]]:
    """Return configured multi-bike camera cockpit profiles (`emonda_slr9_cestbon83`, `domane_slr9_panmout`, `madone7_panmout`)."""
    cfg = load_config()
    raw = cfg.get("bike_cockpit_profiles") or {}
    out: dict[str, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_BIKE_COCKPIT_PROFILES.items()}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                merged = dict(out.get(k, {}))
                merged.update(v)
                out[str(k)] = merged
    return out


def resolve_project_bike_cockpit_profile(
    spec: Optional[dict[str, Any]] = None,
    proj_dir: Optional[Union[Path, str]] = None,
) -> Optional[tuple[str, dict[str, Any]]]:
    """
    Resolve `(profile_id, profile_dict)` for a project from `timeline_spec.json` (`bike_cockpit_profile` /
    `bike_profile` / `bookends.steed_credit`) or `Storyboard.md` (`steed_credit`).
    Returns `None` when no matching road-bike cockpit profile applies (e.g. off-bike walk, hike, or party).
    """
    profiles = get_bike_cockpit_profiles()
    candidates: list[str] = []
    if isinstance(spec, dict):
        for key in ("bike_cockpit_profile", "bike_profile"):
            val = str(spec.get(key) or "").strip()
            if val:
                candidates.append(val)
        bk = spec.get("bookends")
        if isinstance(bk, dict):
            sc = str(bk.get("steed_credit") or "").strip()
            if sc:
                candidates.append(sc)

    if proj_dir is not None and not candidates:
        sb = Path(proj_dir) / "Storyboard.md"
        if sb.exists():
            try:
                sb_txt = sb.read_text(encoding="utf-8")
                m = re.search(r"steed_credit\s*:\s*([^\n]+)", sb_txt)
                if m:
                    candidates.append(m.group(1).strip().strip("\"'"))
            except Exception:
                pass

    for cand in candidates:
        low = cand.lower().strip()
        if low in profiles:
            return low, dict(profiles[low])
        if "domane" in low and "domane_slr9_panmout" in profiles:
            return "domane_slr9_panmout", dict(profiles["domane_slr9_panmout"])
        if "madone" in low and "madone7_panmout" in profiles:
            return "madone7_panmout", dict(profiles["madone7_panmout"])
        if ("emonda" in low or "émonda" in low) and "emonda_slr9_cestbon83" in profiles:
            return "emonda_slr9_cestbon83", dict(profiles["emonda_slr9_cestbon83"])
    return None
