"""Unit tests for `agvs_core.token_profiler` (`agvs-token-profiler`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from agvs_core.token_profiler import (
    _detect_leak_warnings,
    is_gemini_model,
    iter_protobuf_fields,
    parse_conversation_db,
    weighted_quota_millions,
)


def _enc_varint(val: int) -> bytes:
    out = bytearray()
    v = int(val)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_varint(field_no: int, val: int) -> bytes:
    return _enc_varint((field_no << 3) | 0) + _enc_varint(val)


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _enc_varint((field_no << 3) | 2) + _enc_varint(len(data)) + data


def test_protobuf_token_decoder_and_leak_detector(tmp_path: Path) -> None:
    db_path = tmp_path / "deadbeef-1234.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE gen_metadata (idx integer PRIMARY KEY, data blob, size integer NOT NULL DEFAULT 0)")
        conn.execute("CREATE TABLE steps (idx integer, step_type integer, metadata blob)")

        gen_inner = _pb_bytes(19, b"gemini-4-carbon") + _pb_bytes(21, b"Gemini 4 Carbon (High)")
        conn.execute("INSERT INTO gen_metadata(idx, data, size) VALUES (1, ?, ?)", (_pb_bytes(1, gen_inner), len(gen_inner)))

        # Step 1: warm start (30,000 uncached, 0 cached, 500 out)
        s1_meta = (
            _pb_bytes(1, _pb_varint(1, 1797700000))
            + _pb_bytes(9, _pb_varint(2, 30000) + _pb_varint(3, 500) + _pb_varint(5, 0) + _pb_varint(9, 200) + _pb_varint(10, 300))
            + _pb_bytes(20, _pb_varint(3, 1))
        )
        # Step 2: schedule poll tool call
        s2_meta = (
            _pb_bytes(1, _pb_varint(1, 1797700005))
            + _pb_bytes(4, _pb_bytes(2, b"schedule") + _pb_bytes(3, b'{"DurationSeconds":360}'))
        )
        # Step 3: 6 minutes later -> KV-cache cliff (410,000 uncached, 0 cached!)
        s3_meta = (
            _pb_bytes(1, _pb_varint(1, 1797700370))
            + _pb_bytes(9, _pb_varint(2, 410000) + _pb_varint(3, 800) + _pb_varint(5, 0) + _pb_varint(9, 250) + _pb_varint(10, 550))
            + _pb_bytes(20, _pb_varint(3, 1))
        )
        conn.executemany(
            "INSERT INTO steps(idx, step_type, metadata) VALUES (?, ?, ?)",
            [(1, 15, s1_meta), (2, 132, s2_meta), (3, 15, s3_meta)],
        )

    parsed = parse_conversation_db(db_path)
    assert len(parsed["llm_steps"]) == 2
    st_cliff = parsed["llm_steps"][1]
    assert st_cliff["model"] == "Gemini 4 Carbon (High)"
    assert st_cliff["uncached_in"] == 410000
    assert st_cliff["cached_in"] == 0
    assert st_cliff["idle_gap_s"] == 370
    assert st_cliff["out_thinking"] == 550

    assert is_gemini_model("Gemini 4 Carbon (High)") is True
    assert is_gemini_model("Claude Sonnet 5.5 (High)") is False
    assert round(weighted_quota_millions(1_000_000, 10_000_000, 100_000), 2) == 2.60

    flags = _detect_leak_warnings(
        [{"step": i, "ts": 1, "name": "schedule", "arg": ""} for i in range(15)],
        [st_cliff, st_cliff, st_cliff],
    )
    assert any("KV-busts" in f for f in flags)
    assert any("timer/task polls" in f for f in flags)
    assert any("peak 410k ctx" in f for f in flags)
