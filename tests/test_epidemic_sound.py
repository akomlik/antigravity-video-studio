"""Unit tests for agvs_core.epidemic_sound (MCP payload normalization, catalog non-reuse, slugging)."""

from __future__ import annotations

from agvs_core.epidemic_sound import (
    _camel_slug,
    _extract_download_url,
    _extract_recording_nodes,
)


def test_camel_slug_formats_clean_tokens() -> None:
    assert _camel_slug("Get Back in the Game (Instrumental Version)", 26) == "GetBackInTheGameInstrument"
    assert _camel_slug("Walking Song from Levittown", 26) == "WalkingSongFromLevittown"
    assert _camel_slug("", 16) == "Track"


def test_extract_recording_nodes_unwraps_graphql_data_envelope() -> None:
    sample = {
        "data": {
            "recordings": {
                "nodes": [
                    {
                        "recording": {
                            "id": "1dbe52c9-6167-3abb-a0e4-3976dcc94305",
                            "title": "Get Back in the Game (Instrumental Version)",
                            "bpm": 128,
                            "audioFile": {
                                "durationInMilliseconds": 185500,
                                "lqmp3Url": "https://audiocdn.epidemicsound.com/lqmp3/sample.mp3",
                            },
                            "credits": [
                                {"role": "MAIN_ARTIST", "artist": {"name": "Clandestyne"}},
                            ],
                            "stems": [{"type": "DRUMS"}, {"type": "BASS"}, {"type": "INSTRUMENTS"}],
                            "tags": [
                                {"displayName": "Aggressive", "dimension": {"name": "Mood"}},
                                {"displayName": "Rock", "dimension": {"name": "Genre"}},
                            ],
                        }
                    }
                ]
            }
        }
    }
    rows = _extract_recording_nodes(sample)
    assert len(rows) == 1
    r = rows[0]
    assert r["id"] == "1dbe52c9-6167-3abb-a0e4-3976dcc94305"
    assert r["bpm"] == 128
    assert r["duration_s"] == 185.5
    assert r["artist"] == "Clandestyne"
    assert r["mood"] == "Aggressive"
    assert r["genres"] == ["Rock"]
    assert set(r["stems"]) == {"DRUMS", "BASS", "INSTRUMENTS"}


def test_extract_download_url_finds_nested_signed_url() -> None:
    payload = {"data": {"recordingDownload": {"assetUrl": "https://cdn.epidemicsound.com/signed/track.mp3?sig=123"}}}
    assert _extract_download_url(payload) == "https://cdn.epidemicsound.com/signed/track.mp3?sig=123"
