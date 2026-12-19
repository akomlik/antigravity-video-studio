"""
tests/test_v34_speed_and_tiering.py

Unit tests for AGVS Speed & Smart Model-Tiering upgrades:
  1. Centralized model-tier getters (`gemini-4-carbon`, `gemini-4-hydrogen`, `gemini-3.8-flash-tts`,
     `gemini-nano-banana-3` w/ `thinking_level="minimal"`).
  2. Thread-safe concurrent `synthesize_narration` + SHA-256 content-addressed TTS disk cache.
  3. `generate_voiceover_cli_main` skipping retired `ua` and skipping `ru` on `en_only` / `lab_exercise`.
  4. `prepare_paced_voiceovers` skipping up-to-date `_paced.wav` files.
"""

from __future__ import annotations

import base64
import concurrent.futures
import io
import json
import math
import os
import struct
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agvs_core.audio_dsp import prepare_paced_voiceovers
from agvs_core.config import (
    get_fast_helper_model_id,
    get_qa_critic_model_id,
    get_thumbnail_compositor_model_id,
    get_thumbnail_thinking_level,
    get_tts_model_id,
)
from agvs_core.voice_profile import compute_tts_cache_key, synthesize_narration


def _make_clean_sine_wav_bytes(dur_s: float = 0.6, sr: int = 24000, freq_hz: float = 190.0) -> bytes:
    buf = io.BytesIO()
    n = int(dur_s * sr)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        samples = [int(11000 * math.sin(2.0 * math.pi * freq_hz * i / sr)) for i in range(n)]
        wf.writeframes(struct.pack(f"<{n}h", *samples))
    return buf.getvalue()


def test_smart_model_tier_defaults_preserve_quality_and_upgrade_helpers() -> None:
    assert get_qa_critic_model_id() == "gemini-4-carbon"
    assert get_fast_helper_model_id() == "gemini-4-hydrogen"
    assert get_tts_model_id() == "gemini-3.8-flash-tts"
    assert get_thumbnail_compositor_model_id() == "gemini-nano-banana-3"
    assert get_thumbnail_thinking_level() == "minimal"


def test_parallel_tts_worker_threads_and_sha256_disk_cache(tmp_path: Path) -> None:
    wav_bytes = _make_clean_sine_wav_bytes()
    b64_wav = base64.b64encode(wav_bytes).decode("ascii")
    lock = threading.Lock()
    api_calls = 0

    class FakeInteractions:
        def create(self, **kwargs: Any) -> Any:
            nonlocal api_calls
            with lock:
                api_calls += 1
            return SimpleNamespace(output_audio=SimpleNamespace(data=b64_wav))

    fake_client = SimpleNamespace(interactions=FakeInteractions())
    cache_dir = tmp_path / "tts_cache"
    out_dir = tmp_path / "outs"

    # 1. Run 6 concurrent worker threads (verifying zero SIGALRM main-thread crashes)
    lines = [f"Climbing Cap de Formentor switchback number {i}." for i in range(6)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [
            ex.submit(
                synthesize_narration,
                txt,
                out_dir / f"cue_{i}.wav",
                "voice_alex_1",
                fake_client,
                "en",
                cache_dir=cache_dir,
            )
            for i, txt in enumerate(lines)
        ]
        for fut in futs:
            p = fut.result()
            assert p.exists() and p.stat().st_size > 4096

    assert api_calls == 6

    # 2. Re-synthesizing identical lines into a brand-new output directory hits SHA-256 disk cache (0 API calls!)
    out_dir_2 = tmp_path / "outs_rebuild"
    for i, txt in enumerate(lines):
        p2 = synthesize_narration(
            txt,
            out_dir_2 / f"cue_{i}.wav",
            "voice_alex_1",
            fake_client,
            "en",
            cache_dir=cache_dir,
        )
        assert p2.exists() and p2.stat().st_size == len(wav_bytes)
    assert api_calls == 6

    # 3. Changing text invalidates cache key cleanly
    k1 = compute_tts_cache_key("Hello Mallorca.", voice_id="v1", lang="en")
    k2 = compute_tts_cache_key("Hello Formentor.", voice_id="v1", lang="en")
    assert k1 != k2


def test_prepare_paced_voiceovers_skips_up_to_date_paced_wavs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agvs_core.audio_dsp as adsp

    proj_dir = tmp_path / "2026-12-17_Mallorca_Cyclists"
    proj_dir.mkdir(parents=True)

    raw_wav = proj_dir / "voiceover_en_cue01.wav"
    paced_wav = proj_dir / "voiceover_en_cue01_paced.wav"
    wav_bytes = _make_clean_sine_wav_bytes(dur_s=0.8)
    raw_wav.write_bytes(wav_bytes)
    paced_wav.write_bytes(wav_bytes)
    now = time.time()
    os.utime(raw_wav, (now - 10.0, now - 10.0))
    os.utime(paced_wav, (now, now))

    pace_calls = 0

    def _spy_pace(*args: Any, **kwargs: Any) -> None:
        nonlocal pace_calls
        pace_calls += 1

    monkeypatch.setattr(adsp, "pace_and_normalize_vo_cue", _spy_pace)
    monkeypatch.setattr(adsp, "get_audio_duration", lambda p: 0.8)

    res = prepare_paced_voiceovers(
        proj_dir,
        [{"id": "cue01", "start_s": 5.0, "max_dur_s": 10.0}],
        languages=("en",),
    )
    assert pace_calls == 0
    assert "en" in res and len(res["en"]) == 1
    assert "ru" not in res


def test_hardware_aware_worker_governor_reserves_macbook_ui_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    from agvs_core.config import (
        get_local_media_workers,
        get_reserved_ui_cores,
        get_whisper_cpu_threads,
        get_whisper_gpu_workers,
    )

    monkeypatch.delenv("AGVS_MAX_LOCAL_WORKERS", raising=False)
    monkeypatch.delenv("AGVS_RESERVED_UI_CORES", raising=False)
    monkeypatch.delenv("AGVS_WHISPER_GPU_WORKERS", raising=False)

    # 1. Alexander's 10-core (4P + 6E) 24 GB MacBook -> 3 workers * 2 threads = 6 threads max (4 cores + >18 GB RAM free!)
    hw_10c_24g = {"total_cpus": 10, "perf_cores": 4, "eff_cores": 6, "mem_gb": 24.0}
    assert get_reserved_ui_cores(hw_10c_24g) == 3
    assert get_local_media_workers(50, threads_per_worker=2, hw=hw_10c_24g) == 3
    assert get_whisper_gpu_workers() == 1
    assert get_whisper_cpu_threads(hw_10c_24g) == 3

    # 2. 8-core 16 GB MacBook Air -> 2 workers max
    hw_8c_16g = {"total_cpus": 8, "perf_cores": 4, "eff_cores": 4, "mem_gb": 16.0}
    assert get_local_media_workers(50, threads_per_worker=2, hw=hw_8c_16g) == 2

    # 3. 16-core (12P + 4E) 64 GB MacBook Pro Max -> scales up cleanly to 5 workers
    hw_16c_64g = {"total_cpus": 16, "perf_cores": 12, "eff_cores": 4, "mem_gb": 64.0}
    assert get_reserved_ui_cores(hw_16c_64g) == 5
    assert get_local_media_workers(50, threads_per_worker=2, hw=hw_16c_64g) == 5

