---
name: build-timeline
description: Interactive & one-command 4K timeline builder (AGVS v3 / agvs_core). Presents an in-chat clickable alignment card (Primary Language, Music Selection with 10s audio preview, Publishing Mode), writes choices to Storyboard.md automatically, downloads linked YouTube flashbacks, renders GPX corner maps & telemetry HUD, generates standard Google Gemini TTS voice-over (EN/UA/RU), builds the 4-track broadcast audio mix in FilmCraft MCP, exports clean 4K MP4, generates composite thumbnail, metadata & facebook_promo.md, and pauses for review before YouTube upload.
---

# Stage 1: Interactive & Unified Timeline Assembly (`/build-timeline`)

## Purpose & Conversational Zero-IDE Workflow
Use `/build-timeline <folder>` to turn an approved `Storyboard.md` into a finished, broadcast-quality 4K `.mp4` video.

### Core Philosophy: Zero-IDE, Chat-First
- **No Spreadsheets (`cut_table.md` retired):** You never have to inspect or edit a massive spreadsheet of timecodes. Visual review happens where it belongs: by watching the rendered video or scrubbing the live timeline in FilmCraft.
- **No Manual YAML/Markdown Editing:** You never have to switch to IntelliJ IDEA to tweak settings like `primary_audio_language` or `publishing_mode`. The agent presents an **interactive, clickable multiple-choice card** (`ask_question`) directly in the chat, updates `Storyboard.md` on disk automatically, and can play 10-second audio previews of candidate music tracks on your Mac speakers (`afplay`).

---

## Execution Sequence

### Step 1: Bridge & Environment Verification
1. Run `python3 ./.agents/skills/build-timeline/scripts/check_filmcraft_env.py` to enforce FilmCraft $\ge$ `v0.17.0`, auto-sync `filmcraft-cli` if `FilmCraft.app` was updated, and verify bridge capabilities.
2. Ensure FilmCraft is running with render caches isolated to `~/Movies/Cache_And_Previews`:
   ```bash
   mkdir -p ~/Movies/Cache_And_Previews && cd ~/Movies/Cache_And_Previews
   open -a FilmCraft --args --control 9876
   ```
3. If `Storyboard.md` does not yet exist, run `/storyboard <folder>` first to co-create the narrative arc.

---

### Step 2: The In-Chat Clickable Alignment Card (`ask_question`)
Before synthesizing voice-over, rendering GPX maps, or building the timeline, prompt Alexander with **one focused question per turn** using `ask_question` (never bundle all 3 into one card, so each choice receives dedicated focus and cannot be accidentally bulk-submitted):

1. **Question 1: Primary Voice-Over Language**
   - Detect the predominant language spoken in the raw video clips (e.g. Russian, Ukrainian, or English).
   - Options:
     - `(Recommended) Match spoken in clips (<Detected Language>)`
     - `English (for US cycling channel / SJBC teammates)`
     - `Ukrainian`
     - `Russian`
     - `No Voice-Over (Music + live ambient audio only)`

2. **Question 2: Background Music Selection (with Speaker Preview)**
   - Present the top 2 curated royalty-free tracks from `03_Audio_Library/01_Curated_BGM/` matching the project genre & BPM, plus direct access to Alexander's 2,736-track local Mac iMusic library (`personal_music/...`).
   - Use clear, unmistakable action prefixes (`▶️ Listen` vs `✅ Select`):
     - `▶️ Listen to Track #1 ("<Track 1 Name>" — <BPM> BPM, <Genre>)`
     - `▶️ Listen to Track #2 ("<Track 2 Name>" — <BPM> BPM, <Genre>)`
     - `(Recommended) ✅ Select Track #1 ("<Track 1 Name>")`
     - `✅ Select Track #2 ("<Track 2 Name>")`
     - `🎵 Pick / search from my local Mac iMusic collection (2,736 tracks)`
     - `🔍 Search CreatorMix / YouTube Audio Library for a different mood...`
   *(If the user selects a preview, run `afplay -t 10` on the resolved track path via `agvs_core.config.resolve_bgm_track_path()` and immediately re-prompt; if they pick local iMusic, search via `fetch_creatormix_catalog.py --personal --search / --artist` and store `"personal_music/<Artist>/<Album>/<Track>"` portably without copying files into Google Drive).*

3. **Question 3: Archival & AI Creative Treatments (`archival_treatment` / `ai_creative_artifacts`)** *(Only ask when historical B&W/archival scans or explicit creative cutaways exist in `Storyboard.md`)*
   - Default to **authentic real camera footage & archival `memory_dissolve` (`B&W -> Color`)** (never injecting synthetic "plastic AI" people B-roll unasked):
     - `(Recommended) Pure Documentary Cut + Archival Memory Dissolves (100% real footage & Lightroom B&W->Color dissolves)`
     - `2.5D Living Parallax on Historical Scans (<= 3% subtle depth drift)`
     - `Include Warm Vintage Editorial Reconstruction Card for off-camera anecdote`
     - `Opt-in Experimental AI Shot (Painting->Reality Cold Open)`

4. **Question 4: Telemetry HUD Overlays (`gpx_telemetry_hud`)** *(When GPX track is present)*
   - Options:
     - `(Recommended) Auto — On for moving scenes (> 2.0 mph for ride / > 0.8 mph for hike), Off at stops & stills`
     - `Always ON — Show Telemetry HUD on all video clips`
     - `OFF — Hide Telemetry HUD completely (clean screen)`

5. **Question 5: YouTube Publishing Mode & Release Tier (`Option A` vs. `Option B` + `release_tier`)**
   - **`Option A` (Routine Rides & Workouts):** 1 clean 4K EN Master on YouTube (`EN`/`UA`/`RU` `.srt` CC) + `_RU.mp4` on Flickr (auto-rendering `_RU_1080p.mp4` via `PRESET_FLICKR_1080P_LANDSCAPE` whenever the 4K `_RU.mp4` exceeds Flickr's `< 980 MB` / `1 GB` upload cap).
   - **`Option B` (Epic / Signature Cycling Rides [e.g., *Indian Canyons PR*], Couples/Anniversary Films, Travelogues & Architecture):** Dual **4K UHD** Voiced Editions on YouTube (`EN` 4K + `RU` 4K with localized `thumbnail_ru.jpg`, staggered `18–24h` apart via `agvs-release-queue --queue-option-b-ru "+18h"`) + Flickr `< 980 MB` `_RU` upload.
   - **`lab_exercise` Release Tier (`release_tier: "lab_exercise"`):** Hardware/mic/FOV benchmarks, cockpit tests, and raw Simon Horrocks 9-day drills stay permanently `unlisted`, auto-insert into the public playlist `"AGVS Filmmaking & Gear Lab"`, and skip Strava activity title overwriting.
   - Options:
     - `(Recommended for routine rides/workouts) Option A — 1 Clean 4K EN Master (Unlisted) + EN/UA/RU .srt CC + Flickr <980MB _RU`
     - `(Recommended for epic/signature rides, couples/anniversary, travel & architecture) Option B — Dual 4K UHD Voiced Editions (EN 4K + RU 4K staggered 18–24h, ~2x Reach) + Flickr <980MB _RU`
     - `Lab / Gear / Course Drill (release_tier: lab_exercise) — Permanent Unlisted in "AGVS Filmmaking & Gear Lab" playlist (no Strava title overwrite)`
     - `English Only (1 4K Master, Unlisted)`

6. **Question 6: Flickr Publishing Choice**
   - Options:
     - `(Recommended) Russian Edition (_RU.mp4) — For family & classmates (bypasses YouTube censorship)`
     - `Both EN Master + RU Edition`
     - `English Master Only`
     - `Skip Flickr for now`

**Automatic Persistence:** Once Alexander selects his choices and submits the form, the agent writes the selected language, music tracks, HUD setting, and publishing modes (YouTube and Flickr) directly into Section 5 of `Storyboard.md` on disk. **Zero window switching, zero manual file edits.**

---

### Step 3: Fetch B-Roll & Render GPX Widgets
1. **YouTube Flashbacks:** If `Storyboard.md` links an `@akomlik` YouTube URL, pull the slice via `fetch_yt_broll_clip.py`. If low-res ($< 720\text{p}$), frame it as a **62% centered Picture-in-Picture (PiP) card** with an 8px warm white border over a soft-blurred 4K photo backdrop (`low_res_broll_mode: pip_card`).
2. **GPX Widgets:** If a `.gpx` track is present, run `gpx_widgets.py` to generate:
   - **Corner Route Map (`V2`, top-right, 3.5s):** 26% width, 82% opacity, cyan route + orange progress + glowing marker dot.
   - **Telemetry HUD (`V2`, bottom-right, auto):** Displayed only on riding scenes where speed $\ge 5\text{ mph}$, grade $\ge 4\%$, or 3s power $\ge 150\text{ W}$.
3. **Signature AGVS Bookends (`agvs_bookends.py`):** If `agvs_bookends.enabled: true` in Section 5 (default), run `agvs_bookends.py` to generate:
   - **Opening Pre-Flight Postcard (`bookend_intro_4K.mp4`, 3.5s):** Composites the first 3.5s of opening footage inside a -2.0° tilted white postcard frame over a 4K topographic GPX route canvas with the AGVS aerospace stamp, dynamic motto, and ticket-stub manifest bar.
   - **Closing Post-Ride Bar Tab & Credits (`bookend_outro_4K.mp4`, 4.5s):** Composites the final 4.5s of timeline footage inside a +1.5° tilted postcard with "Wish you were here! — AGVS" on the left, alongside the "AGVS Production Receipt / Credits Card" on the right. **Bookend Camera-Audio Mute Law:** Both opening and closing bookend MP4s MUST embed digital silence (`anullsrc`) and suppress `A1` camera audio (`a1_gain: -60.0` / omitted from `A1`), so stray camera speech or background noise NEVER leaks behind the intro/outro postcards—only clean `A2` music (+ `A3` stingers) plays!

---

### Step 4: Synthesize Voice-Over & Ear-Tested 4-Track Broadcast Mix (`agvs_core.audio_dsp`)
1. **Single-Pass Studio-Dry Replicated Voice-Over (`A4`):**
   - Run `generate_voiceover.py` using Alexander's custom voice persona (resolved dynamically via `$GEMINI_VOICE_ID` from 1Password / `0o600` local cache) to synthesize scene-synced 48 kHz stereo narration (`-16 LUFS` single-pass Studio-Dry, `1.00x` natural speech speed—never applying `atempo > 1.0` or double-dereverb).
   - **Same-Language Dialogue Honor Law:** Never place voice-over in language $L$ over live camera dialogue spoken in that same language $L$ (`verify_no_same_language_vo_dialog_overlap`). Duck foreign-language dialogue by `-12 dB` under translation VO.
2. **Live Dialogue Normalization (`A1`):**
   - Extract and normalize camera conversation using sample-accurate `atrim` + `120 Hz` high-pass filter + post-mix `dynaudnorm` (`-16.0 dB` mean / `-1.0 dB` peak). Remove overlapping SFX.
3. **Midrange-Weighted BGM Audio Architecture (`A2`):**
   - Measure BGM loudness behind a 4th-order `180 Hz` high-pass filter (`24 dB/oct`, ignoring sub-bass inflation) with Mandatory Peak Headroom Guard ($\le -1.5\text{ dBFS}$), automatic `+1.5 dB` mellow/chillhop (`< 95 BPM` / chill / ambient / warm / lofi) offset, and `1800 Hz` (`+2.0 dB`) presence EQ.
   - Keep open riding/visual swells at **`-15.7 to -17.2 dB` midrange RMS** (`max_riding_lufs = -15.5 LUFS`) and apply a smooth keyframed **`11.0–12.5 dB` broadcast duck** (`11.5 dB` default) under VO/live speech to **`~ -27 to -28.5 LUFS`**—clear voice intelligibility while keeping warm musical rhythm alive (never crushing music into a `-36 LUFS` black hole).
   - Verify every live `A1` speech cut starts/ends in a quiet valley (`+0.50–0.85s` tail decay hold or L-cut audio overhang + `12–25 ms` micro-fades—zero clipped sentences!).
   - Begin with a punchy `0–5s` hook + rising music intro, include `2–3` genuine `15–40s` VO-free musical swells, and end with a unified single-source **`2.2s`** half-sine outro fade (`curve=hsin`) matching the visual dip-to-black.
4. **Captions (`C1`):**
   - Set `burnCaptions: false` and `enabled: false` inside `.fcproj` so the 4K video frame has **zero burned-in bottom titles** (subtitles served via `.srt`).

---

### Step 5: Declarative Timeline Build (`timeline_spec.json` + `build_timeline.py`) & Mandatory Live Preview Gate
1. **Zero-Script Project Law (Strictly Enforced):**
   - **NEVER create or clone per-project Python scripts** (`assemble_<project>.py` or `build_<project>_overlays.py`) inside `04_Project_Catalog/YEAR/<project_name>/`.
   - Write the declarative `04_Project_Catalog/YEAR/<project_name>/timeline_spec.json` and run:
     ```bash
     python3 .agents/skills/build-timeline/scripts/build_timeline.py --project-dir "04_Project_Catalog/YEAR/<project_name>"
     ```
   - `build_timeline.py` automatically:
     - Enforces `check_zero_project_scripts_preflight()` and `check_bgm_non_reuse_preflight()`.
     - **Universal Unit Law (Imperial for EN, Metric for All Other Languages):** Master English edition strictly uses Imperial units (`mi`, `ft`, `mph`), while ANY and ALL non-English editions (Russian, Ukrainian, Spanish, German, French, etc.) strictly use Metric units (`km`, `m`, `km/h`, `°C`) across voiceover narrations, `.srt` subtitles, on-screen badges, telemetry HUDs, and bookends.
     - Renders all Warm Vintage Parchment character/flashback badges on `V2` (100% localized with font parity and metric units for non-English editions), **edition-targeted single-language translation cards on `V3`** (clean, zero redundant cards when speaking native edition language), and **1Hz Live Dynamic Telemetry HUD series on `V4` (`live_hud/` Imperial for Master EN, and `live_hud_ru/` Metric for Russian Edition, strictly terminating at cut boundaries when stopping)** via `render_declarative_overlays()`. Also generates fully localized opening/closing AGVS signature bookends on `V1` (`bookend_*_4K_RU.mp4`).
     - Enforces the **Mandatory Peak Headroom Guard** (ceiling <= `-1.5 dBFS`) via `calculate_bgm_gains()` (`180 Hz` midrange RMS, `max_riding_lufs = -15.5`) with smooth **`11.5 dB` keyframed speech ducking** (`~ -27.5 LUFS` under speech), `+1.5 dB` mellow offset + `1.8 kHz` presence EQ, and L-cut live-dialogue tail protection.
     - Builds and polishes `<project_name>.fcproj` (and `<project_name>_RU.fcproj` when `edition_visual_mode == "localized_4k_render"`, enforcing `verify_and_repair_v1_continuity` **after** bookends are attached so 0 black-frame tick gaps exist), running **Apple Neural Engine `Vision` Full-Bleed Ken Burns Choreography (`4%–12%` calm travel + `1.5–2.5s` steady landing hold) & Restrained Cinema Transitions (`agvs_core.still_choreography`, Article IV)** (`85%+` beat-aligned hard cuts, handle-safe `film_dissolve` / `cross_dissolve` on temporal/still boundaries, subtle `light_leak` strictly on rare historical flashbacks, and closing `1.5s` `dip_to_black`—zero cheesy `push`/`slide`/`soft_wipe` wipes and max one focal overlay on screen at a time).
2. **Open Live in FilmCraft GUI:** `build_timeline.py` automatically launches `FilmCraft.app` (`v0.18.0+`) with the `.fcproj` file so Alexander can press Spacebar and play the timeline immediately.
3. **🛑 MANDATORY PRE-RENDER GATE (NEVER RENDER MP4 WITHOUT USER OK):**
   - **STOP HERE** before running `--render-export`.
   - Ask Alexander in chat:
     *"Timeline `.fcproj` is built and loaded in FilmCraft! Please play/scrub it in FilmCraft and let me know if any cuts, audio levels, or overlays need tweaking—or say **'OK to render'** to export the final 4K MP4 and Russian edition."*

---

### Step 6: Export 4K MP4, Russian Edition (`_RU.mp4`) & Metadata Package (Only After User Approves Timeline)
1. **Render 4K Master & Lossless Russian Remux (`_RU.mp4`):** Once Alexander approves the timeline in FilmCraft, run:
   ```bash
   python3 .agents/skills/build-timeline/scripts/build_timeline.py --project-dir "04_Project_Catalog/YEAR/<project_name>" --render-export
   ```
   *(Or if only audio/subtitles changed after a render, pass `--mux-audio-only` to remux in `0.4s` without re-encoding 4K video frames!)*
3. **Metadata, Thumbnails & Social/Flickr Package:** Run `generate_youtube_metadata.py` to create:
   - `youtube_metadata.json` (Imperial stats, hook-first title, chapters, localized text)
   - `thumbnail.jpg`, `thumbnail_ua.jpg`, `thumbnail_ru.jpg`
   - `facebook_promo.md` (Facebook Curiosity Hook + First Comment, Direct Story, Bilingual, and the **📸 Flickr Publishing Box** with Russian title, description, tags, and album recommendation).

---

### Step 7: Final Upload Approval Gate
1. Present the export summary, hook-first title, and thumbnail previews in chat.
2. **MANDATORY UPLOAD GATE (NEVER AUTO-UPLOAD):** Pause and ask:
   *"4K MP4 (`<project_name>.mp4` and `_RU.mp4`) exported to `~/Movies/Exports/YEAR/`. Ready to publish to YouTube (`/publish-youtube`) and Flickr (`/publish-flickr`)?"*
