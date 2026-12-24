"""
agvs_core/voice_profile.py
Secure stateful replicated voice registration & multilingual voice-over TTS synthesis
via Google GenAI SDK (`gemini-3.8-flash-tts`), persisting `$GEMINI_VOICE_ID` exclusively
to 1Password (`Private/envvar:GEMINI_VOICE_ID`) and 0o600 local `~/.config/antigravity_studio/voice_id.json`.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from agvs_core.audio_dsp import STUDIO_DRY_CORE_FILTER, audit_tts_vocal_fry_tail
from agvs_core.config import (
    find_binary,
    get_fast_helper_model_id,
    get_gemini_voice_id,
    get_local_secret_voice_cache_file,
    get_studio_root,
    get_tts_cache_dir,
    get_tts_model_id,
    mask_secret,
    resolve_project_scratch_file,
)


def load_dotenv_if_needed(studio_root: Optional[Path] = None) -> None:
    root = studio_root or get_studio_root()
    env_file = root / ".env"
    if not os.environ.get("GEMINI_API_KEY") and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def ensure_24k_mono_wav(src_path: Path, out_path: Path) -> Path:
    """Converts any audio file to 24kHz mono PCM WAV required by Gemini voice replication."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg")
    subprocess.run(
        [ffmpeg_bin, "-y", "-i", str(src_path), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(out_path)],
        check=True,
        capture_output=True,
    )
    return out_path


def store_voice_id_securely(
    new_voice_id: str,
    project_dir: Optional[Path] = None,
    mode: str = "prompted",
    display_name: str = "Alexander clean CA vocie 3",
) -> None:
    """Stores voice ID in 1Password (`Private`) and 0o600 local cache, syncing any git-ignored local overrides."""
    op_bin = find_binary("op", required=False)
    if op_bin:
        try:
            check = subprocess.run(
                [op_bin, "item", "get", "envvar:GEMINI_VOICE_ID", "--vault", "Private"],
                capture_output=True,
                text=True,
                check=False,
            )
            if check.returncode == 0:
                subprocess.run(
                    [op_bin, "item", "edit", "envvar:GEMINI_VOICE_ID", f"credential[concealed]={new_voice_id}", "--vault", "Private"],
                    check=True,
                    capture_output=True,
                )
            else:
                subprocess.run(
                    [
                        op_bin,
                        "item",
                        "create",
                        "--category",
                        "API_CREDENTIAL",
                        "--vault",
                        "Private",
                        "--title",
                        "envvar:GEMINI_VOICE_ID",
                        f"credential[concealed]={new_voice_id}",
                    ],
                    check=True,
                    capture_output=True,
                )
        except Exception as exc:
            print(f"  Note: 1Password CLI update skipped or unavailable: {exc}")

    payload = json.dumps(
        {
            "voice_id": new_voice_id,
            "mode": mode,
            "display_name": display_name,
            "registered_via": "agvs_core.voice_profile",
        },
        indent=2,
    )
    voice_json = get_local_secret_voice_cache_file()
    voice_json.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(voice_json.parent, 0o700)
    voice_json.write_text(payload, encoding="utf-8")
    os.chmod(voice_json, 0o600)

    root = get_studio_root()
    legacy_voice_json = root / "03_Audio_Library/03_Voice_Profile/voice_id.json"
    if legacy_voice_json.exists():
        legacy_voice_json.write_text(payload, encoding="utf-8")
        os.chmod(legacy_voice_json, 0o600)

    env_file = root / ".env"
    if env_file.exists():
        lines = env_file.read_text(encoding="utf-8").splitlines()
        if any(ln.strip().startswith("GEMINI_VOICE_ID=") for ln in lines):
            updated = [
                f"GEMINI_VOICE_ID={new_voice_id}" if ln.strip().startswith("GEMINI_VOICE_ID=") else ln
                for ln in lines
            ]
            env_file.write_text("\n".join(updated) + "\n", encoding="utf-8")

    os.environ["GEMINI_VOICE_ID"] = new_voice_id

    if project_dir and (project_dir / "Storyboard.md").exists():
        sb_file = project_dir / "Storyboard.md"
        text = sb_file.read_text(encoding="utf-8")
        text = re.sub(r'voiceover_persona:\s*(?:"[^"]+"|\S+)', 'voiceover_persona: "$GEMINI_VOICE_ID"', text)
        sb_file.write_text(text, encoding="utf-8")


DEFAULT_STANDARD_VOICE = "Charon"
DEFAULT_LIVELY_NARRATION_STYLE = "moderately upbeat, relaxed everyday conversation"


def ensure_custom_voice(client: Any, use_replicated: bool = False) -> str:
    """
    Returns the configured Gemini TTS voice (`$GEMINI_VOICE_ID`, e.g. standard voice `Charon` / `Orus`
    or a prompted/studio voice persona), defaulting to Google's clean standard baritone (`Charon`)
    unless `use_replicated=True` is explicitly requested (replicated voice cloning was retired as
    inaudible/unreliable and burned API quota).
    """
    resolved = get_gemini_voice_id()
    if resolved:
        return resolved

    voice_id_file = get_local_secret_voice_cache_file()
    if voice_id_file.exists():
        data = json.loads(voice_id_file.read_text(encoding="utf-8"))
        if data.get("voice_id"):
            return str(data["voice_id"])

    if not use_replicated:
        return DEFAULT_STANDARD_VOICE

    voice_dir = get_studio_root() / "03_Audio_Library/03_Voice_Profile"
    ref_wav = voice_dir / "alexander_komlik_reference_24k.wav"
    consent_wav = voice_dir / "alexander_komlik_consent_24k.wav"
    if not ref_wav.exists():
        raise FileNotFoundError(f"Reference voice WAV not found at {ref_wav}")

    source_b64 = base64.b64encode(ref_wav.read_bytes()).decode("utf-8")
    if consent_wav.exists():
        consent_b64 = base64.b64encode(consent_wav.read_bytes()).decode("utf-8")
        replicated_voice = client.voices.create(
            store=True,
            voice={
                "model": "gemini-3.8-flash-tts",
                "type": "replicated",
                "display_name": "Alexander Komlik Replicated Voice",
                "replicated": {
                    "source_audio": {"mime_type": "audio/wav", "data": source_b64},
                    "consent_audio": {"mime_type": "audio/wav", "data": consent_b64},
                },
            },
        )
        store_voice_id_securely(replicated_voice.id)
        print(f"Created persistent replicated voice ID: {mask_secret(replicated_voice.id)}")
        return str(replicated_voice.id)

    analysis = client.interactions.create(
        model=get_fast_helper_model_id(),
        input=[
            {
                "type": "user_input",
                "content": [
                    {"type": "audio", "mime_type": "audio/wav", "data": source_b64},
                    {
                        "type": "text",
                        "text": (
                            "Listen to this speaker's vocal timbre, resonance, pitch register, and subtle Eastern European-"
                            "inflected American English accent. Write a concise 2-sentence Voice Design prompt for a TTS voice "
                            "model speaking at a natural, upbeat, warm conversational storytelling pace."
                        ),
                    },
                ],
            }
        ],
    )
    voice_prompt = (analysis.output_text or "").strip() or (
        "A warm, grounded male baritone in his early 60s with a natural, upbeat conversational cadence and a subtle "
        "Eastern European-inflected American accent, speaking with relaxed storytelling warmth and friendly energy."
    )
    created_voice = client.voices.create(
        store=True,
        voice={
            "model": "gemini-3.8-flash-tts",
            "type": "prompted",
            "display_name": "Alexander Komlik Narrator Persona",
            "gender": "male",
            "language_code": "en-US",
            "prompted": {"input": voice_prompt},
        },
    )
    store_voice_id_securely(created_voice.id)
    print(f"Created persistent custom voice ID: {mask_secret(created_voice.id)}")
    return str(created_voice.id)


# Spoken TTS Phonetic Lexicon for Mallorcan / Balearic Toponyms & Local Landmarks.
# Applied ONLY to text sent into `gemini-3.8-flash-tts`, keeping standard orthography in `.srt` subtitles!
MALLORCA_TTS_PHONETICS_EN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bRestaurante\s+Bonaire\b", re.IGNORECASE), "Restaurahnteh Bonair"),
    (re.compile(r"\bBonaire\b", re.IGNORECASE), "Bonair"),
    (re.compile(r"\bPorta\s+del\s+Moll\b", re.IGNORECASE), "Porta del Moy"),
    (re.compile(r"\bBodega\s+del\s+Sol\b", re.IGNORECASE), "Boh-deh-gah del Sohl"),
    (re.compile(r"\bBadia\b", re.IGNORECASE), "Badeea"),
    (re.compile(r"\bPollen[çc]a\b", re.IGNORECASE), "Poyensa"),
    (re.compile(r"\bBarcar[èeé]s\b", re.IGNORECASE), "Barcaress"),
    (re.compile(r"\bAriany\b", re.IGNORECASE), "Ah-ree-ah-nee"),
    (re.compile(r"\bAlc[úu]dia\b", re.IGNORECASE), "Al KOO dya"),
    (re.compile(r"\bCan\s+Picafort\b", re.IGNORECASE), "Kahn Peekah-fort"),
    (re.compile(r"\bPlatja\s+de\s+Muro\b", re.IGNORECASE), "Plah-jah deh Moo-roh"),
    (re.compile(r"\bEs\s+Foguer[óo]\b", re.IGNORECASE), "Ess Foh-geh-roh"),
    (re.compile(r"\bBar\s+Can\s+Jordi\b", re.IGNORECASE), "Bar Kahn Zhor-dee"),
    (re.compile(r"\bPetra\b", re.IGNORECASE), "Peh-trah"),
    (re.compile(r"\brepecho\b", re.IGNORECASE), "reh-peh-choh"),
    (re.compile(r"\bfrito\s+mallorqu[íi]n\b", re.IGNORECASE), "freeto mayor-keen"),
    (re.compile(r"\brobiol\s+de\s+cabell\s+d['’][àa]ngel\b", re.IGNORECASE), "roh-bee-ohl deh kah-bey dahn-jel"),
    (re.compile(r"\bpastisset\s+de\s+cabell\s+d['’][àa]ngel\b", re.IGNORECASE), "pahs-tee-set deh kah-bey dahn-jel"),
    (re.compile(r"\bTorrent\s+de\s+Son\s+Baul[óo]\b", re.IGNORECASE), "Toh-rent deh Sohn Bow-loh"),
    (re.compile(r"\bSon\s+Baul[óo]\b", re.IGNORECASE), "Sohn Bow-loh"),
    (re.compile(r"\bAntonia\b", re.IGNORECASE), "Ahn-toh-nee-ah"),
    (re.compile(r"\bVer[óo]nica\b", re.IGNORECASE), "Veh-roh-nee-kah"),
    (re.compile(r"\bYanin\b", re.IGNORECASE), "Yah-neen"),
    (re.compile(r"\bDesigual\b", re.IGNORECASE), "Deh-zee-gwahl"),
    (re.compile(r"\bentrec[ôo]te\b", re.IGNORECASE), "ahn-treh-koht"),
    (re.compile(r"\bcroquetas\b", re.IGNORECASE), "kroh-keh-tahs"),
    (re.compile(r"\bS[óo]ller\b", re.IGNORECASE), "Soyer"),
    (re.compile(r"\bLlucmajor\b", re.IGNORECASE), "Yookmayor"),
    (re.compile(r"\bLluc\b", re.IGNORECASE), "Yook"),
    (re.compile(r"\bCala\s+Millor\b", re.IGNORECASE), "Cala Miyor"),
    (re.compile(r"\bValldemossa\b", re.IGNORECASE), "Valdemossa"),
    (re.compile(r"\bB[úu]ger\b", re.IGNORECASE), "Boo-zhe"),
    (re.compile(r"\bAndratx\b", re.IGNORECASE), "Andrach"),
    (re.compile(r"\bFelanitx\b", re.IGNORECASE), "Felanich"),
    (re.compile(r"\bMarratx[íi]\b", re.IGNORECASE), "Marrachee"),
    (re.compile(r"\bDei[àa]\b", re.IGNORECASE), "Day-ah"),
    (re.compile(r"\bSkalki\b", re.IGNORECASE), "Skall-key"),
)

# Russian LLM-TTS Anti-Atlas Guard:
# Even when Cyrillic text says `Пойенса` or hyphenated `Пой-енса` / `Пай-энса` near landmarks like
# `Pro Cycle Hire`, Gemini TTS's LLM encoder recognizes single-word *Port de Pollença* and reverts
# to atlas pronunciation `Польенса` (`л`). Splitting with a space (`Пой енс-`, `Порт дэ Пой енс-`)
# coalesces seamlessly in spoken Russian (`[pɐˈjensə]`) while deterministically blocking `л`-insertion.
_RU_TTS_ANTI_ATLAS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bGarmin\b", re.IGNORECASE), "Га\u0301рмин"),
    (re.compile(r"\b(Г|г)арми\u0301?н([а-яё]*)\b"), "\\1а\u0301рмин\\2"),
    (re.compile(r"\bStrava\b", re.IGNORECASE), "Стра\u0301ва"),
    (re.compile(r"\b(С|с)трава([а-яё]*)\b"), "\\1тра\u0301ва\\2"),
    (re.compile(r"Порт-де-Пойенс([а-яё]*)", re.IGNORECASE), r"Порт дэ Пой енс\1"),
    (re.compile(r"Бадия-де-Пойенс([а-яё]*)", re.IGNORECASE), r"Бадия дэ Пой енс\1"),
    (re.compile(r"Пойенс([а-яё]*)", re.IGNORECASE), r"Пой енс\1"),
    (re.compile(r"\bchile\s+relleno\b", re.IGNORECASE), "чи\u0301ли рэй е\u0301но"),
    (re.compile(r"\brelleno\b", re.IGNORECASE), "рэй е\u0301но"),
    (re.compile(r"(р|Р)(?:елье|ейе|ие)\u0301?н([оауеы][а-яё]*)"), r"\1эй е́н\2"),
    (re.compile(r"\bpaella\b", re.IGNORECASE), "па э\u0301йя"),
    (re.compile(r"(п|П)аэ(?:ль|й)([яюеий][а-яё]*)"), r"\1а э́й\2"),
    (re.compile(r"(т|Т)орти(?:ль|й)([яюеий][а-яё]*)"), r"\1орти́ й\2"),
    (re.compile(r"(к|К)есади(?:ль|й)([яюеий][а-яё]*)"), r"\1есади́ й\2"),
    (re.compile(r"\b(А|а)льку\u0301?ди([а-яё]*)\b"), "\\1льку\u0301дь\\2"),
    (re.compile(r"\bRestaurante\s+Bonaire\b", re.IGNORECASE), "Рестаурантэ Бонайрэ"),
    (re.compile(r"\bBonaire\b", re.IGNORECASE), "Бонайрэ"),
    (re.compile(r"\bBodega\s+del\s+Sol\b", re.IGNORECASE), "Бодэга дэль Соль"),
    (re.compile(r"\bBar\s+Can\s+Jordi\b", re.IGNORECASE), "Бар Кан Жорди"),
    (re.compile(r"\bEs\s+Foguer[óo]\b", re.IGNORECASE), "Эс Фогеро"),
    (re.compile(r"\brepecho\b", re.IGNORECASE), "рэпэчо"),
    (re.compile(r"\bDesigual\b", re.IGNORECASE), "Дэзигуаль"),
)

_UA_TTS_LATIN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bGarmin\b", re.IGNORECASE), "Га\u0301рмін"),
    (re.compile(r"\b(Г|г|Ґ|ґ)армі\u0301?н([а-яіїєґ]*)\b"), "\\1а\u0301рмін\\2"),
    (re.compile(r"\bStrava\b", re.IGNORECASE), "Стра\u0301ва"),
    (re.compile(r"\b(С|с)трава([а-яіїєґ]*)\b"), "\\1тра\u0301ва\\2"),
    (re.compile(r"\b(А|а)льку\u0301?ді([а-яіїєґ]*)\b"), "\\1ль ку\u0301дь\\2"),
    (re.compile(r"\bchile\s+relleno\b", re.IGNORECASE), "чи\u0301лі рей є\u0301но"),
    (re.compile(r"\brelleno\b", re.IGNORECASE), "рей є\u0301но"),
    (re.compile(r"(р|Р)(?:ельє|ейє|елье|ейе)\u0301?н([оауе][а-яіїєґ]*)"), r"\1ей є́н\2"),
    (re.compile(r"\bpaella\b", re.IGNORECASE), "па е\u0301йя"),
    (re.compile(r"(п|П)а[еэ](?:ль|й)([яюєїій][а-яіїєґ]*)"), r"\1а е́й\2"),
    (re.compile(r"(т|Т)орт[іи](?:ль|й)([яюєїій][а-яіїєґ]*)"), r"\1орті́ й\2"),
    (re.compile(r"(к|К)есад[іи](?:ль|й)([яюєїій][а-яіїєґ]*)"), r"\1есаді́ й\2"),
    (re.compile(r"\bRestaurante\s+Bonaire\b", re.IGNORECASE), "Рестауранте Бонайре"),
    (re.compile(r"\bBonaire\b", re.IGNORECASE), "Бонайре"),
    (re.compile(r"\bBodega\s+del\s+Sol\b", re.IGNORECASE), "Бодеґа дель Соль"),
    (re.compile(r"\bBar\s+Can\s+Jordi\b", re.IGNORECASE), "Бар Кан Жорді"),
    (re.compile(r"\bEs\s+Foguer[óo]\b", re.IGNORECASE), "Ес Фоґеро"),
    (re.compile(r"\brepecho\b", re.IGNORECASE), "репечо"),
    (re.compile(r"\bDesigual\b", re.IGNORECASE), "Дезіґуаль"),
)

_SPOKEN_LANG_KEYS = frozenset({"en", "ua", "uk", "ru", "es"})


def apply_tts_phonetics(
    text: str,
    lang: str = "en",
    custom_phonetics: Optional[dict[str, str]] = None,
) -> str:
    """
    Rewrites Mallorcan/Balearic place names into local phonetic spellings exclusively for TTS audio
    synthesis, leaving `.srt` subtitle files and metadata in clean standard orthography.
    """
    out = str(text)
    norm_lang = (lang or "en").strip().lower()
    if norm_lang == "uk":
        norm_lang = "ua"

    if custom_phonetics:
        for src_word, phonetic_word in custom_phonetics.items():
            if src_word:
                out = out.replace(src_word, phonetic_word)

    if norm_lang == "en":
        for pat, repl in MALLORCA_TTS_PHONETICS_EN:
            out = pat.sub(repl, out)
    elif norm_lang in ("ru", "ua"):
        from agvs_core.telemetry_gpx import normalize_mallorca_toponyms

        out = normalize_mallorca_toponyms(out, lang=norm_lang)
        if norm_lang == "ru":
            for pat, repl in _RU_TTS_ANTI_ATLAS_PATTERNS:
                out = pat.sub(repl, out)
        elif norm_lang == "ua":
            for pat, repl in _UA_TTS_LATIN_PATTERNS:
                out = pat.sub(repl, out)

    return out


def _capitalize_sentence_starts(s: str) -> str:
    """Uppercase the first letter after sentence-ending punctuation `.`, `!`, or `?`."""
    return re.sub(
        r"(^|[.!?]\s+)([a-zа-яёіїєґáéíóúñ])",
        lambda m: m.group(1) + m.group(2).upper(),
        s,
    )


def sanitize_tts_vocal_fry_punctuation(text: str, retry_attempt: int = 1) -> str:
    """
    Clean trailing ellipses, em-dashes, semicolons, and run-on multi-clause drops into crisp
    declarative sentences so Gemini TTS maintains clean subglottal support without vocal-fry tail drop-offs.
    """
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""

    # Preserve terminal `?` or `!`, otherwise strip trailing ellipses/dashes/commas/semicolons to crisp `.`
    terminal = "!" if cleaned.endswith("!") else ("?" if cleaned.endswith("?") else ".")
    cleaned = re.sub(r"(?:\.{2,}|[…—–\-;:,.\s])+$", "", cleaned).strip()
    if not cleaned:
        return ""

    before_breaks = cleaned
    # Split internal ellipses, em/en-dashes, spaced hyphens, and semicolons into crisp sentence boundaries
    cleaned = re.sub(r"\s*(?:\.{2,}|…|—|–|--|;)\s*", ". ", cleaned)
    cleaned = re.sub(r"\s+-\s+", ". ", cleaned)

    # Split run-on multi-clause drops if retry >= 2 or if pass 1 had no dashes/ellipses to break
    need_clause_split = retry_attempt >= 2 or (cleaned == before_breaks and len(cleaned) > 55 and "," in cleaned)
    if need_clause_split:
        cleaned = re.sub(
            r",\s+(?=(?:and|but|until|while|so|yet|though|although|пока|доки|а|но|та|і|хотя|хоча)\b)",
            ". ",
            cleaned,
            flags=re.IGNORECASE,
        )
        if retry_attempt >= 2 and len(cleaned) > 65 and ", " in cleaned:
            cleaned = re.sub(r",\s+", ". ", cleaned)

    cleaned = re.sub(r"\.\s*\.", ".", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".,;:")
    cleaned = _capitalize_sentence_starts(cleaned)
    return f"{cleaned}{terminal}"


def compute_tts_cache_key(
    spoken_text: str,
    *,
    voice_id: str,
    lang: str,
    style: Optional[str] = None,
    model_id: Optional[str] = None,
) -> str:
    """Compute a deterministic SHA-256 cache key for a single synthesized TTS take."""
    eff_model = (model_id or get_tts_model_id()).strip()
    payload = json.dumps(
        {
            "v": 1,
            "model": eff_model,
            "voice_id": voice_id.strip(),
            "lang": lang.strip().lower(),
            "style": (style or "").strip(),
            "spoken_text": spoken_text,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def synthesize_narration(
    text: str,
    out_wav: Path,
    voice_id: str,
    client: Any,
    lang: str = "en",
    style: Optional[str] = None,
    custom_phonetics: Optional[dict[str, str]] = None,
    max_vocal_fry_retries: int = 2,
    cache_dir: Optional[Path] = None,
) -> Path:
    """
    Synthesizes conversational narration via Gemini TTS (`speech_metadata.style` omitted by default
    so prosody varies naturally across sentences; Mallorcan TTS phonetics applied automatically),
    audits the synthesized WAV tail via `audit_tts_vocal_fry_tail`, automatically sanitizes clause
    punctuation & retries (up to `max_vocal_fry_retries=2`) if vocal-fry drop-off is detected, and
    writes clean raw PCM WAV for single-pass `-16 LUFS` `STUDIO_DRY_VO_FILTER` normalization.
    """
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tts_model = get_tts_model_id()
    initial_spoken = apply_tts_phonetics(text, lang=lang, custom_phonetics=custom_phonetics)
    cache_wav: Optional[Path] = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        ckey = compute_tts_cache_key(
            initial_spoken,
            voice_id=voice_id,
            lang=lang,
            style=style,
            model_id=tts_model,
        )
        cache_wav = cache_dir / f"{ckey}.wav"
        if cache_wav.exists() and cache_wav.stat().st_size > 4096:
            if out_wav.resolve() != cache_wav.resolve():
                shutil.copy2(cache_wav, out_wav)
            print(f"  [TTS-CACHE HIT] Reused cached take -> {out_wav.name} ({out_wav.stat().st_size // 1024} KB)", flush=True)
            return out_wav

    def _alarm_handler(signum: int, frame: Any) -> None:
        raise TimeoutError("Gemini TTS request exceeded 28s hard wall-clock timeout")

    max_retries = max(0, int(max_vocal_fry_retries))
    try_wavs: list[Path] = []
    best_wav: Optional[Path] = None
    best_rank: tuple[Any, ...] | None = None
    tid_tag = threading.get_ident()

    try:
        for fry_attempt in range(max_retries + 1):
            candidate_text = (
                text if fry_attempt == 0 else sanitize_tts_vocal_fry_punctuation(text, retry_attempt=fry_attempt)
            )
            spoken_text = (
                initial_spoken
                if fry_attempt == 0
                else apply_tts_phonetics(candidate_text, lang=lang, custom_phonetics=custom_phonetics)
            )

            text_part: dict[str, Any] = {"type": "text", "text": spoken_text}
            if style and style.strip():
                text_part["annotations"] = [
                    {
                        "type": "speech_metadata",
                        "style": style.strip(),
                    }
                ]

            try_wav = out_wav.with_suffix(f".raw24k.t{tid_tag}.try{fry_attempt}.wav")
            try_wavs.append(try_wav)
            last_err: Optional[Exception] = None
            for attempt in range(3):
                old_handler = None
                use_sigalrm = hasattr(signal, "SIGALRM") and (threading.current_thread() is threading.main_thread())
                try:
                    if use_sigalrm:
                        old_handler = signal.signal(signal.SIGALRM, _alarm_handler)
                        signal.alarm(28)
                    interaction = client.interactions.create(
                        model=tts_model,
                        input=[
                            {
                                "type": "user_input",
                                "content": [text_part],
                            }
                        ],
                        response_format={"type": "audio"},
                        generation_config={"speech_config": [{"voice": voice_id}]},
                        timeout=25.0,
                        automatic_continuation=False,
                        store=False,
                    )
                    if use_sigalrm:
                        signal.alarm(0)
                    try_wav.write_bytes(base64.b64decode(interaction.output_audio.data))
                    last_err = None
                    break
                except Exception as exc:
                    if use_sigalrm:
                        signal.alarm(0)
                    last_err = exc
                    print(f"  [Attempt {attempt + 1}/3] Gemini TTS retry ({exc})...", flush=True)
                    time.sleep(2.0 * (attempt + 1))
                finally:
                    if use_sigalrm and old_handler is not None:
                        signal.signal(signal.SIGALRM, old_handler)

            if last_err is not None:
                raise RuntimeError(f"Gemini TTS failed after 3 attempts: {last_err}")

            fry_audit = audit_tts_vocal_fry_tail(try_wav)
            rank = (
                not bool(fry_audit["has_vocal_fry"]),
                -len(fry_audit.get("reasons") or []),
                float(fry_audit.get("tail_rms_drop_db", 0.0)),
                float(fry_audit.get("tail_median_f0_hz", 0.0)),
            )
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_wav = try_wav

            if not fry_audit["has_vocal_fry"]:
                break

            if fry_attempt < max_retries:
                print(
                    f"  [TTS-FRY-GUARD] Vocal-fry tail detected in '{out_wav.name}' "
                    f"(reasons={fry_audit['reasons']}, tail_f0={fry_audit['tail_median_f0_hz']}Hz, "
                    f"rms_drop={fry_audit['tail_rms_drop_db']}dB) -> sanitizing punctuation & retrying "
                    f"({fry_attempt + 1}/{max_retries})...",
                    flush=True,
                )

        assert best_wav is not None
        best_wav.replace(out_wav)
        if cache_wav is not None and out_wav.exists() and out_wav.stat().st_size > 4096:
            tmp_c = cache_wav.with_suffix(f".tmp.{tid_tag}.wav")
            shutil.copy2(out_wav, tmp_c)
            tmp_c.replace(cache_wav)
    finally:
        for tw in try_wavs:
            tw.unlink(missing_ok=True)

    print(f"Synthesized raw voice-over take -> {out_wav} ({out_wav.stat().st_size // 1024} KB)", flush=True)
    return out_wav


def generate_voiceover_cli_main(argv: Optional[list[str]] = None) -> None:
    load_dotenv_if_needed()
    from google import genai
    from google.genai.types import HttpRetryOptions

    p = argparse.ArgumentParser(description="Generate multilingual voice-over narration in Alexander's voice")
    p.add_argument("--project-dir", required=True, help="Path to 04_Project_Catalog/YEAR/<project_name>")
    p.add_argument("--voice-id", help="Optional explicit Gemini `voice_...` ID")
    p.add_argument("--style", default=None, help="Optional speech_metadata.style (default: omitted for natural intonation)")
    p.add_argument("--recreate-voice", action="store_true")
    p.add_argument("--only", help="Optional comma-separated lang:part filter, e.g. en:cue01,ru:cue01")
    p.add_argument("--skip-existing", action="store_true")
    p.add_argument(
        "--force-tts",
        action="store_true",
        help="Synthesize AI TTS even when human_vo/voiceover_<lang>_<cue>.wav recordings exist in project folder",
    )
    from agvs_core.config import get_cloud_io_workers

    p.add_argument("--no-cache", action="store_true", help="Bypass SHA-256 TTS disk cache")
    p.add_argument(
        "--max-workers",
        type=int,
        default=get_cloud_io_workers(),
        help="Concurrent TTS synthesis threads (default: studio.conf performance.cloud_io_workers = 4)",
    )
    args = p.parse_args(argv)

    voice_id_file = get_local_secret_voice_cache_file()
    if args.recreate_voice and voice_id_file.exists():
        voice_id_file.unlink()

    only_set = set(args.only.split(",")) if args.only else None
    proj_dir = Path(args.project_dir).expanduser().resolve()
    scripts_path = proj_dir / "narration_scripts.json"
    if not scripts_path.exists():
        raise FileNotFoundError(f"narration_scripts.json not found in {proj_dir}.")

    scripts = json.loads(scripts_path.read_text(encoding="utf-8"))
    spec_for_pub: dict[str, Any] = {}
    spec_p = proj_dir / "timeline_spec.json"
    if spec_p.exists():
        try:
            spec_for_pub = json.loads(spec_p.read_text(encoding="utf-8"))
        except Exception:
            spec_for_pub = {}

    # Skip retired `ua` and skip `ru` when `en_only` / `lab_exercise` (unless explicitly requested via `--only`)
    need_ru = True
    try:
        from agvs_core.timeline_builder import should_render_secondary_ru_edition

        prim_l = str(spec_for_pub.get("primary_language") or "en").strip().lower()
        need_ru = (prim_l == "ru") or should_render_secondary_ru_edition(proj_dir, spec_for_pub)
    except Exception:
        need_ru = True

    phonetics_cfg = scripts.get("tts_phonetics") if isinstance(scripts.get("tts_phonetics"), dict) else {}
    default_style = args.style if args.style is not None else str(scripts.get("default_style") or DEFAULT_LIVELY_NARRATION_STYLE)
    cue_styles_cfg = scripts.get("cue_styles") if isinstance(scripts.get("cue_styles"), dict) else {}

    def _make_client() -> Any:
        return genai.Client(
            http_options={
                "api_version": "v1beta",
                "client_args": {"timeout": 45.0},
                "retry_options": HttpRetryOptions(attempts=1),
            }
        )

    main_client = _make_client()
    voice_id = args.voice_id or ensure_custom_voice(main_client)
    eff_cache_dir = None if (args.no_cache or args.recreate_voice) else get_tts_cache_dir()

    from agvs_core.config import find_human_vo_take

    tasks: list[tuple[str, Path, str, str]] = []
    for lang, val in scripts.items():
        l_low = lang.lower()
        if l_low not in _SPOKEN_LANG_KEYS:
            continue
        explicit_lang_requested = bool(only_set and any(tok == l_low or tok.startswith(f"{l_low}:") for tok in only_set))
        if l_low == "ua" and not explicit_lang_requested:
            continue
        if l_low == "ru" and not need_ru and not explicit_lang_requested:
            continue
        if isinstance(val, dict):
            for seg_key, seg_text in val.items():
                if only_set and f"{lang}:{seg_key}" not in only_set and lang not in only_set:
                    continue
                dest_scratch = resolve_project_scratch_file(proj_dir, f"voiceover_{lang}_{seg_key}.wav", for_write=True)
                human_take = None if args.force_tts else find_human_vo_take(proj_dir, lang, seg_key)
                if human_take is not None:
                    dest_scratch.parent.mkdir(parents=True, exist_ok=True)
                    dry_sidecar = dest_scratch.with_suffix(dest_scratch.suffix + ".studio_dry")
                    needs_stage = (
                        not dest_scratch.exists()
                        or dest_scratch.stat().st_mtime < human_take.stat().st_mtime
                        or not dry_sidecar.exists()
                    )
                    if needs_stage:
                        shutil.copy2(human_take, dest_scratch)
                        dry_sidecar.write_text("agvs_human_vo=1\n", encoding="utf-8")
                        paced_scr = resolve_project_scratch_file(
                            proj_dir, f"voiceover_{lang}_{seg_key}_paced.wav", for_write=False
                        )
                        if paced_scr.exists():
                            paced_scr.unlink(missing_ok=True)
                    print(f"[HUMAN-VO] Staged recorded human voice -> {human_take.name}", flush=True)
                    continue
                seg_style = str(cue_styles_cfg.get(seg_key) or default_style)
                tasks.append((
                    seg_text,
                    dest_scratch,
                    lang,
                    seg_style,
                ))
        elif isinstance(val, str):
            if only_set and lang not in only_set:
                continue
            tasks.append((
                val,
                resolve_project_scratch_file(proj_dir, f"voiceover_{lang}.wav", for_write=True),
                lang,
                default_style,
            ))

    pending = [
        item for item in tasks
        if not (args.skip_existing and item[1].exists() and item[1].stat().st_size > 10000)
    ]
    if not pending:
        return

    tls = threading.local()

    def _run_one(idx_and_item: tuple[int, tuple[str, Path, str, str]]) -> Path:
        idx, (t_txt, t_wav, t_lang, t_style) = idx_and_item
        t_client = getattr(tls, "client", None)
        if t_client is None:
            t_client = main_client if max(1, int(args.max_workers)) == 1 else _make_client()
            tls.client = t_client
        print(f"[{idx}/{len(pending)}] Synthesizing {t_lang.upper()} -> {t_wav.name}...", flush=True)
        lang_phonetics = phonetics_cfg.get(t_lang) if isinstance(phonetics_cfg.get(t_lang), dict) else None
        return synthesize_narration(
            t_txt,
            t_wav,
            voice_id,
            t_client,
            t_lang,
            style=t_style,
            custom_phonetics=lang_phonetics,
            cache_dir=eff_cache_dir,
        )

    workers = max(1, min(int(args.max_workers), len(pending)))
    if workers == 1:
        for i_item in enumerate(pending, 1):
            _run_one(i_item)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_run_one, i_item) for i_item in enumerate(pending, 1)]
            for fut in concurrent.futures.as_completed(futures):
                fut.result()


def register_voice_cli_main(argv: Optional[list[str]] = None) -> None:
    root = get_studio_root()
    load_dotenv_if_needed(root)
    from google import genai

    voice_cloning_dir = root / "03_Audio_Library/00_Voice_Cloning"
    parser = argparse.ArgumentParser(description="Register a replicated voice via Gemini 3.8 Flash TTS")
    parser.add_argument("--ref", type=Path, default=voice_cloning_dir / "my_voice_sample.wav")
    parser.add_argument("--consent", type=Path, default=voice_cloning_dir / "voice_consent.wav")
    parser.add_argument("--display-name", default="Alexander")
    parser.add_argument("--project-dir", type=Path, default=None)
    parser.add_argument("--resynthesize", action="store_true", default=False)
    args = parser.parse_args(argv)

    ref_file = args.ref.expanduser().resolve()
    consent_file = args.consent.expanduser().resolve()
    if not ref_file.exists():
        raise FileNotFoundError(f"Reference voice audio not found: {ref_file}")
    if not consent_file.exists():
        raise FileNotFoundError(f"Consent statement audio not found: {consent_file}")

    tmp_ref = voice_cloning_dir / ".tmp_ref_24k.wav"
    tmp_consent = voice_cloning_dir / ".tmp_consent_24k.wav"
    ensure_24k_mono_wav(ref_file, tmp_ref)
    ensure_24k_mono_wav(consent_file, tmp_consent)

    source_b64 = base64.b64encode(tmp_ref.read_bytes()).decode("utf-8")
    consent_b64 = base64.b64encode(tmp_consent.read_bytes()).decode("utf-8")
    tmp_ref.unlink(missing_ok=True)
    tmp_consent.unlink(missing_ok=True)

    client = genai.Client(http_options={"api_version": "v1beta"})
    replicated_voice = client.voices.create(
        store=True,
        voice={
            "model": "gemini-3.8-flash-tts",
            "type": "replicated",
            "display_name": args.display_name,
            "replicated": {
                "source_audio": {"mime_type": "audio/wav", "data": source_b64},
                "consent_audio": {"mime_type": "audio/wav", "data": consent_b64},
            },
        },
    )
    voice_id = replicated_voice.id
    print(f"Registered replicated voice {mask_secret(voice_id)} -> storing in 1Password & 0o600 cache.")
    store_voice_id_securely(voice_id, project_dir=args.project_dir)

    if args.resynthesize and args.project_dir and args.project_dir.exists():
        child_env = dict(os.environ, GEMINI_VOICE_ID=voice_id)
        gen_script = root / ".agents/skills/build-timeline/scripts/generate_voiceover.py"
        build_script = root / ".agents/skills/build-timeline/scripts/build_timeline.py"
        subprocess.run([sys.executable, str(gen_script), "--project-dir", str(args.project_dir)], env=child_env, check=True)
        subprocess.run([sys.executable, str(build_script), "--project-dir", str(args.project_dir)], check=True)
