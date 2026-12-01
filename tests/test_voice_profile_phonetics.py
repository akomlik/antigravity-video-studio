"""Tests for Mallorcan TTS phonetic lexicon and natural-prosody (omitted speech_metadata.style) synthesis."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agvs_core.voice_profile import apply_tts_phonetics, synthesize_narration


def test_apply_tts_phonetics_english_mallorca_lexicon():
    src = (
        "Riding from Bonaire and Restaurante Bonaire through Pollença to Port de Pollença and Barcarès Marina, "
        "past Badia de Pollença, Ariany, Alcúdia, Can Picafort, Platja de Muro, Es Fogueró, Petra, "
        "Sóller, Lluc, Llucmajor, Cala Millor, Valldemossa, Búger, "
        "Andratx, Felanitx, Marratxí, Deià, and Skalki for frito mallorquín."
    )
    out = apply_tts_phonetics(src, lang="en")
    assert "Bonaire" not in out
    assert "Bonair" in out
    assert "Boh-nigh-reh" not in out
    assert "Restaurahnteh Bonair" in out
    assert "Pollença" not in out
    assert "Poyensa" in out
    assert "Port de Poyensa" in out
    assert "Barcaress Marina" in out
    assert "Badeea de Poyensa" in out
    assert "Ah-ree-ah-nee" in out
    assert "Al KOO dya" in out
    assert "Ahl-koo-dee-ah" not in out
    assert "Kahn Peekah-fort" in out
    assert "Plah-jah deh Moo-roh" in out
    assert "Ess Foh-geh-roh" in out
    assert "Peh-trah" in out
    assert "freeto mayor-keen" in out
    assert "Soyer" in out
    assert "Yook," in out
    assert "Yookmayor" in out
    assert "Cala Miyor" in out
    assert "Valdemossa" in out
    assert "Boo-zhe" in out
    assert "Andrach" in out
    assert "Felanich" in out
    assert "Marrachee" in out
    assert "Day-ah" in out
    assert "Skall-key" in out


def test_apply_tts_phonetics_russian_anti_atlas_guard_and_ukrainian():
    ru_src = "Из Бонайре через Пойенсу в Порт-де-Пойенса мимо Алькудии на острове Мальорка и в Сольер к монастырю Льюк."
    ru_out = apply_tts_phonetics(ru_src, lang="ru")
    assert "Пой енсу" in ru_out
    assert "Порт дэ Пой енса" in ru_out
    assert "Альку\u0301дьи" in ru_out
    assert "Пойенс" not in ru_out
    assert "Польенс" not in ru_out
    assert "Майорка" in ru_out
    assert "Сойер" in ru_out
    assert "Йук" in ru_out

    ua_src = "Поїздка з Алькудії через Польєнсу та Сольєр на Мальорці."
    ua_out = apply_tts_phonetics(ua_src, lang="ua")
    assert "Аль ку\u0301дьї" in ua_out
    assert "Поєнсу" in ua_out
    assert "Соєр" in ua_out
    assert "Майорці" in ua_out


def test_synthesize_narration_omits_style_by_default_and_applies_phonetics(tmp_path: Path):
    calls: list[dict[str, Any]] = []

    class _FakeInteractions:
        def create(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            fake_pcm = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
            return SimpleNamespace(output_audio=SimpleNamespace(data=base64.b64encode(fake_pcm).decode("ascii")))

    fake_client = SimpleNamespace(interactions=_FakeInteractions())

    out_default = tmp_path / "vo_default.wav"
    subtitle_text = "Easy spin to Pollença and Barcarès."
    synthesize_narration(subtitle_text, out_default, "Charon", fake_client, lang="en")

    assert out_default.exists()
    assert len(calls) == 1
    part0 = calls[0]["input"][0]["content"][0]
    assert part0["text"] == "Easy spin to Poyensa and Barcaress."
    assert "annotations" not in part0
    assert calls[0]["store"] is False

    # Explicit style override still works when requested
    out_styled = tmp_path / "vo_styled.wav"
    synthesize_narration(
        "Climbing through CustomTown.",
        out_styled,
        "Charon",
        fake_client,
        lang="en",
        style="warm, relaxed storytelling",
        custom_phonetics={"CustomTown": "Kustom-Town"},
    )
    assert len(calls) == 2
    part1 = calls[1]["input"][0]["content"][0]
    assert part1["text"] == "Climbing through Kustom-Town."
    assert part1["annotations"] == [{"type": "speech_metadata", "style": "warm, relaxed storytelling"}]
