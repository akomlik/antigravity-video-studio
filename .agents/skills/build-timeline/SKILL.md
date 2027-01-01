---
name: build-timeline
description: Interactive & one-command 4K timeline builder (AGVS v3.3 / agvs_core). Presents an in-chat clickable alignment card (Primary Language, Music Selection with 10s audio preview, Publishing Mode), writes choices to Storyboard.md automatically, downloads linked YouTube flashbacks, renders GPX corner maps & telemetry HUD, generates Google Gemini TTS voice-over (EN + RU only; UA voiced/video edition production is retired), builds the 4-track broadcast audio mix & .fcproj, runs the Autonomous Closed-Loop Multimodal QA Critic (run_autonomous_timeline_qa up to 3 self-healing passes until P0=0 & P1=0 with qa_audit_report.md saved) BEFORE pausing for human review, exports Primary 4K MP4 + Flickr 1080p _RU.mp4 (or Dual 4K for Option B), and generates composite thumbnail, metadata & facebook_promo.md.
---

# Stage 1: Interactive & Unified Timeline Assembly (`/build-timeline`)

## Purpose & Conversational Zero-IDE Workflow
Use `/build-timeline <folder>` to turn an approved `Storyboard.md` into a finished, broadcast-quality 4K `.mp4` video.

### Core Philosophy: Zero-IDE, Chat-First & Zero-Leak Context Discipline
- **No Spreadsheets (`cut_table.md` retired):** You never have to inspect or edit a massive spreadsheet of timecodes. Visual review happens where it belongs: by watching the rendered video or scrubbing the live timeline in FilmCraft.
- **No Manual YAML/Markdown Editing:** You never have to switch to IntelliJ IDEA to tweak settings like `primary_audio_language` or `publishing_mode`. The agent presents an **interactive, clickable multiple-choice card** (`ask_question`) directly in the chat, updates `Storyboard.md` on disk automatically, and can play 10-second audio previews of candidate music tracks on your Mac speakers (`afplay`).
- **Strict Anti-Token-Leak Execution Law (Black-Box CLIs & Zero Timer Polling):**
  - **NEVER** `read_file` on `agvs_core/*.py` engine modules or full `.system_generated/tasks/*.log` files inside a movie build chat (run the CLI scripts directly; on error inspect only `tail -n 35` of stderr/stdout).
  - **NEVER** call `schedule` timers or `manage_task(status)` polling loops while waiting on `generate_voiceover.py`, `build_timeline.py`, `qa_critic`, or 4K exports — pass `NotificationTimeoutSeconds: 1200` (`20 min`) to `run_command` and end your turn immediately so the reactive completion wakeup fires **once** without cold-busting `400k+`-token KV caches every 5 minutes!
  - Use targeted `edit_file` hunks on `timeline_spec.json` / `Storyboard.md` rather than writing `patch_spec_v1..v7.py` generator scripts repeatedly into conversation history.

---

## Execution Sequence

### Step 1: Bridge & Environment Verification
1. Run `python3 ./.agents/skills/build-timeline/scripts/check_filmcraft_env.py` to enforce FilmCraft $\ge$ `v0.17.0`, auto-sync `filmcraft-cli` if `FilmCraft.app` was updated, and verify bridge capabilities.
2. Ensure FilmCraft is running with render caches isolated to `~/Movies/Cache_And_Previews`:
   ```bash
   mkdir -p ~/Movies/Cache_And_Previews && cd ~/Movies/Cache_And_Previews
   open -a FilmCraft --args --control 9876
   ```
3. If `Storyboard.md` does not yet exist, is still an unrefined ingest skeleton (`storyboard_status: created_skeleton_needs_refinement`), OR does not yet have an approved **3-Tier Thought-Line & Scene Table (`Short YT Performance` / `Medium Recommended Compromise` / `Full Set Documentary`) with Projected Movie Runtimes** (Article I — mapping 100% of `transcript.md` `#01..#N` utterances), run `/storyboard <folder>` first and **present that 3-Tier Scene & Runtime Table for Alexander's tier/row selection before building `.fcproj`** *(exception: when Alexander explicitly instructs an overnight zero-touch batch to `"make, render, and publish"`, generate the full 3-Tier Table into `Storyboard.md` Section 1b and build the **`Medium (Recommended Compromise)`** tier automatically)*.

---

### Step 2: Two-Stage Side-Panel Multimedia Cockpit (`agvs-cockpit --stage creative` -> `--stage publish`)
- **Part 1 (`--stage creative`, Pre-Build Creative Alignment):** Whenever Alexander already pasted a **Part 1 Creative Recipe** from `<project>_cockpit_part1.html` (`creative_settings`, `cut_tier`, `selected_music`, `visual_treatments`, `selected_stills`, `kept_scenes`), persist those choices into `Storyboard.md` and **skip all sequential `ask_question` / `afplay -t 10` prompts below — jump straight to Step 3!** (Switching **Controlling Ideas** in Part 1 automatically cascades `linked_treatments`, `drop_scenes`, `recommended_tier`, `recommended_vo_lang`, and `recommended_music` unless manually overridden by the user.)
- **Part 2 (`--stage publish`, Pre-Render & Multi-Platform Release Matrix — Shown Right After `run_autonomous_timeline_qa` Passes!):** Once `.fcproj` passes `qa_critic` (`P0=0, P1=0`), candidate `thumbnail*.jpg` files are generated, and `agvs-release-queue status` next-open slots are checked, populate `packaging` + `platforms` in `cockpit_spec.json`, register `<Artifact Directory Path>/<project>_cockpit_part2.html`, and run `./.venv/bin/agvs-cockpit --spec ... --stage publish --html-out ...` so Alexander reviews the **4-Surface Title Preview (`YT` / `Strava` / `Chat Sidebar`), Composite Thumbnails, and Orthogonal Per-Platform Columns (`YouTube EN` | `YouTube RU` | `Flickr` | `+ future platforms`: `Publish?`, `Audio`, `Resolution` with 3-Regime Dynamic Flickr `< 1 GiB` `4K UHD` [`<= ~6m 30s` @ `>= 20 Mbps`] vs. `1080p HD` [`> ~6m 30s`] auto-selection, `Visibility/Privacy`, `Flip-to-Public Policy`, `Queue Priority`)** in one click right alongside FilmCraft!
- Use `ask_question` below **only** as a lightweight fallback if a single choice wasn't covered in the Cockpit:

1. **Question 1: Primary Voice-Over Language**
   - Detect the predominant language spoken in the raw video clips (e.g. Russian, Ukrainian, or English).
   - Options:
     - `(Recommended) Match spoken in clips (<Detected Language>)`
     - `English (for US cycling channel / SJBC teammates)`
     - `Russian`
     - `No Voice-Over (Music + live ambient audio only)`
     *(Note: Ukrainian `UA` voiced/video edition production is retired—synthesize only `EN` + `RU` TTS stems and export only Primary `4K` + Secondary `1080p` Flickr `_RU.mp4` for `Option A`, or Dual `4K` `EN` + `RU` for `Option B`.)*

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

5. **Question 5: Publishing Mode & Secondary Language Tier (`Option A` Default vs. Special `Option B` — Mutually Exclusive Flickr vs. Dual-YouTube!)**
   - **`Option A` (Everyday Default — Primary `4K` YouTube + Confirmed `< 1 GiB` Flickr `_RU`, 4K-Preferred Up to `~6m 30s`):** 1 clean 4K `EN` Master on YouTube + **when confirmed**, Flickr `_RU.mp4` preferring **`3840×2160` `4K UHD`** whenever duration fits `< 1 GiB` at `>= 20 Mbps` (`<= ~6m 30s` via native 4K or smart VideoToolbox rate-cap), and stepping down to `1080p` (`localized_flickr_1080p` / `PRESET_FLICKR_1080P_LANDSCAPE`) only on longer `> ~6m 30s` films.
   - **`Option B` (Special Movies Only [e.g., *Director's Cuts*, *Epic Milestone Films*] — Dual YouTube, Flickr Dropped Entirely!):** Uploads Primary `EN` 4K + Secondary `RU` 4K (`thumbnail_ru.jpg`, staggered `18–24h` via `agvs-release-queue`) to **YouTube ONLY**—**Flickr is dropped entirely (`flickr_publishing: "skip"`)** so zero duplicate Flickr transcodes or uploads ever run!
   - **`en_only` / `lab_exercise`:** Renders **only `1` video (`EN` 4K Master)**—zero `_RU` render and zero Flickr upload (`lab_exercise` stays permanently `unlisted` in `"AGVS Filmmaking & Gear Lab"` without overwriting Strava ride titles).
   - Options:
     - `(Recommended Default) Option A — 1 Clean 4K EN Master on YouTube + 1080p (<980MB) _RU on Flickr`
     - `English Only — 1 Clean 4K EN Master on YouTube (skip _RU render & skip Flickr)`
     - `Special / Director's Cut (Option B) — Dual 4K EN + RU on YouTube (staggered 18–24h; drops Flickr entirely)`
     - `Lab / Gear / Course Drill (release_tier: lab_exercise) — Permanent Unlisted 4K EN Only in "AGVS Filmmaking & Gear Lab"`

5b. **Question 5b: Flickr Viewing Privacy (`flickr_privacy`)** *(Ask whenever `Option A` / Flickr `_RU` is selected and `flickr_privacy` was not already chosen in `/storyboard` or designated restricted in chat)*
   - Options:
     - `(Recommended for Routine Cycling Rides) Public on Flickr (is_public=1)`
     - `Friends & Family Only on Flickr (is_public=0, is_friend=1, is_family=1 — personal / family / restricted)`
     - `Family Only on Flickr (is_public=0, is_friend=0, is_family=1)`
     - `Private (Only You) on Flickr`
   *(Whenever Alexander mentions during chat back-and-forth that a movie is restricted / Family-only / not for wide public, automatically persist `flickr_privacy: "friends_family"` and `audience_restricted: true` into `Storyboard.md`, `timeline_spec.json`, and `youtube_metadata.json` so `/publish-flickr` uploads with those exact restrictions from byte 0 rather than fixing permissions afterward!)*

**Automatic Persistence:** Once Alexander selects his choices and submits the form, the agent writes the selected language, music tracks, HUD setting, and publishing modes (YouTube and Flickr) directly into Section 5 of `Storyboard.md` on disk. **Zero window switching, zero manual file edits.**

---

### Step 3: Export Curated Lightroom Stills (`lr_curated/`), Fetch B-Roll & Render GPX Widgets
0. **On-Demand Lightroom Curated Still Sync (`lightroom` MCP `export_photos` -> `<raw_dir>/lr_curated/`, `LR_Published_4K` Retired):**
   - Whenever the project includes real-camera stills (`.HEIC`/RAW) **OR movie-selected BleeqUP Rover / standalone `.JPG` stills referenced in `Storyboard.md` / `timeline_spec.json`** (unselected Rover snapshots remain excluded from bulk import), run `agvs-hygiene import-stills --project "<folder>" --open-lr` **BEFORE** final timeline build/export and pause for Alexander's semi-manual Lightroom enhancements (especially White Balance warming on Rover `HDR: ON` low-light / mountain-shade stills where shaded asphalt turns bluish right next to neutral-grey DJI video, plus architectural leveling, `16:9` crop, AI wire/pole removal, or `⌘⌥⇧⌫` rejection).
   - Check which stills survived Alexander's Lightroom culling & perfection via `lightroom` MCP (`get_collection_photos` on `Last Import — To Review` or `search_photos` by keyword `"AGVS|Movies|<project>"` / folder), and export **ONLY the surviving curated stills** via `lightroom` MCP `export_photos` (`destination: "<raw_dir>/lr_curated"`, `format: "jpeg"`, `quality: 95`, `on_existing: "overwrite"`), referencing `lr_curated/<IMG_XXXX>.jpg` in `timeline_spec.json` and `thumbnail*.jpg` (and rendering historical `.lrcat` flashbacks on demand into `<raw_dir>/archival/`).
   - **iPhone Gyro-Level & Vertical Plumb-Line Guard:** `lr_curated/` exports bypass `ensure_polished_movie_still` 100% untouched, and iPhone stills are NEVER auto-rotated onto 2-point perspective rooflines.
1. **YouTube Flashbacks:** If `Storyboard.md` links an `@akomlik` YouTube URL, pull the slice via `fetch_yt_broll_clip.py`. If low-res ($< 720\text{p}$), frame it as a **62% centered Picture-in-Picture (PiP) card** with an 8px warm white border over a soft-blurred 4K photo backdrop (`low_res_broll_mode: pip_card`).
2. **GPX Widgets, Mandatory ClimbPro/DescentPro Segment HUD (`animated_climb_scroll` + `lap_summary_card`) & Diegetic 3rd-Person Insert Illusion:** If a `.gpx` track is present:
   - **Dynamic Course Map (`kind: "animated_course_map"`, `track: "V3"`, `top_right`):** Silver-rimmed Edge-1040 live GPS map card at major scene openings/transitions.
   - **Flat/Rolling Telemetry HUD (`track: "V4"`, `bottom_right`, `hud_theme: "edge1040"`, `hud_layout: "landscape"`, `auto`):** Displayed automatically on flat/rolling moving cuts (`speed > 2.0 mph`) with live 7-step Xert `MPA & Power` coloring.
   - **Mandatory ClimbPro & DescentPro Segment HUD (`kind: "animated_climb_scroll"` + `kind: "lap_summary_card"`, `track: "V4"`, `replaces_hud: true`):** On **EVERY** timed/sustained climb (Garmin/Strava lap) AND **EVERY** continuous filmed descent (slicing `start_idx..end_idx` directly from the filmed GPX rollout-to-bottom-intersection window whenever no Garmin Lap button was pressed!), declare `kind: "animated_climb_scroll"` (`profile_mode: "static_full"`, `layout: "landscape"`, `position: "bottom_right"`, `replaces_hud: true`, `track: "V4"`, with `windows: [{"t0", "t1", "lap0", "lap1"}]` mapped to each cut's exact lap timestamp) across **100% of every visible cut of the climb and descent**, immediately followed at segment finish by a `3.2s` full-screen `kind: "lap_summary_card"` (`replaces_hud: true`, `track: "V4"`). Keep major climbs and fast descents **VO-free (`A4` silent)** as pure `-15.5 LUFS` music swells, and show continuous filmed fast descents uncut (or zero-rewind multi-cam synced) from top rollout to bottom turnout!
   - **Solo-Filmmaker Diegetic 3rd-Person Insert Illusion (*"Survivorman" Rule*):** Whenever a 3rd-person roadside tripod shot (e.g., `iPhone IMG_*.mov` on a boulder/wall with baked-in GPS) was filmed by riding back down after a climb/pass, **NEVER narrate or badge that it was staged** and **NEVER include behind-the-scenes setup/turnaround/re-climb clips**—splice it seamlessly at its exact GPS position on the real effort with `animated_climb_scroll`'s `windows` cursor advancing unbroken across it as if a roadside cameraman shot it live!
3. **Signature AGVS Bookends (`agvs_bookends.py`):** If `agvs_bookends.enabled: true` in Section 5 (default), run `agvs_bookends.py` to generate:
   - **Opening Pre-Flight Postcard (`bookend_intro_4K.mp4`, 3.5s):** Composites the first 3.5s of opening footage inside a -2.0° tilted white postcard frame over a 4K topographic GPX route canvas with the AGVS aerospace stamp, dynamic motto, and ticket-stub manifest bar.
   - **Closing Post-Ride Bar Tab & Credits (`bookend_outro_4K.mp4`, 4.5s):** Composites the final 4.5s of timeline footage inside a +1.5° tilted postcard with "Wish you were here! — AGVS" on the left, alongside the "AGVS Production Receipt / Credits Card" on the right. **Bookend Camera-Audio Mute Law:** Both opening and closing bookend MP4s MUST embed digital silence (`anullsrc`) and suppress `A1` camera audio (`a1_gain: -60.0` / omitted from `A1`), so stray camera speech or background noise NEVER leaks behind the intro/outro postcards—only clean `A2` music (+ `A3` stingers) plays!

---

### Step 4: Synthesize Voice-Over & Ear-Tested 4-Track Broadcast Mix (`agvs_core.audio_dsp`)
1. **Single-Pass Studio-Dry Replicated Voice-Over (`A4`):**
   - Run `generate_voiceover.py` using Alexander's custom voice persona (resolved dynamically via `$GEMINI_VOICE_ID` from 1Password / `0o600` local cache) to synthesize scene-synced 48 kHz stereo narration (`-16 LUFS` single-pass Studio-Dry, `1.00x` natural speech speed—never applying `atempo > 1.0` or double-dereverb).
   - **Same-Language Dialogue Honor Law:** Never place voice-over in language $L$ over live camera dialogue spoken in that same language $L$ (`verify_no_same_language_vo_dialog_overlap`). Duck foreign-language dialogue by `-12 dB` under translation VO.
2. **Live Dialogue Gate, Effort Congruence & Complete 4-Beat Thought Arcs (`A1` vs. `A4` — Article II):**
   - **Field-Note Transmutation:** Keep solo forward-POV on-move speech on `A1` (`boosted_dialogs`) **ONLY** when acoustically clean (`Mic Mini` NC active, `SNR >= 14 dB`) AND effort-congruent (steep climb summit, `30 MPH` sprint, brief `2–4s` surprise spark, or 2-person banter / visible face). Whenever mic NC was forgotten, wind buffets the mic, or above-Zone-2 labored breathing contradicts calm visuals/music or analytical commentary (camera UI, road surface, mount swaps), bed/mute `A1` and voice the rider's thoughts in first-person `A4` VO structured as a complete **4-Beat Thought Arc (`Surprise → Rationalization → Conclusion → Acceptance`)**—never leaving orphan out-of-context `A1` phrases!
   - Extract and normalize kept `A1` dialogue using sample-accurate `atrim` + `240 Hz` 4th-order HPF + `-12 dB` lexical inter-word wind gate + `0.35s` J/L crossfades on outdoor riding (`speed_mph >= 12`, `120 Hz` HPF indoors) to `-16.0 LUFS` (`<= -1.5 dBFS` peak). Remove overlapping SFX.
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
     - Renders all Warm Vintage Parchment character/flashback badges on `V2` (100% localized with font parity and metric units for non-English editions), **deterministic 4K Pillow PNG bilingual speech cards on `V3`** (`use_vector_gfx=False`, `max_chars_per_page=48`, 2-line hierarchy: `60pt Crimson` spoken original above `76pt Espresso Bold` edition translation, covering every foreign `whisper-cli` `A1` segment via `ensure_foreign_speech_v3_cards()`), per-panel split-screen corner labels (`HB · LOCKED` / `WIDE · LEAN`), and **1Hz Live Dynamic Telemetry HUD series on `V4` (`live_hud/` Imperial for Master EN, and `live_hud_ru/` Metric for Russian Edition, strictly terminating at cut boundaries when stopping)** via `render_declarative_overlays()`. Also generates fully localized opening/closing AGVS signature bookends on `V1` (`bookend_*_4K.mp4` / `_RU.mp4` with live moving Polaroid video, `<= 6` single-line `44–50pt` outro bullets, and `>= 4.5s` readable hold).
     - Enforces the **Mandatory Peak Headroom Guard** (ceiling <= `-1.5 dBFS`) via `calculate_bgm_gains()` (`180 Hz` midrange RMS, `max_riding_lufs = -15.5`) with smooth **`11.5 dB` keyframed speech ducking** (`BGM_SPEECH_MERGE_GAP_S = 2.5s` anti-pumping merge plateau, `-2.0 dB` @ `2.2 kHz` rock guitar dip under VO), `240 Hz` 4th-order HPF + `-10 dB` inter-word wind attenuation + `0.35s` J/L crossfades on outdoor riding speech (`speed_mph >= 12`), TTS vocal-fry tail audit, and strict `total_v1_ticks == max_audio_track_ticks` audio clamping.
     - Builds and polishes `<project_name>.fcproj` (and `<project_name>_RU.fcproj` when `edition_visual_mode == "localized_4k_render"`, enforcing `verify_and_repair_v1_continuity` **after** bookends are attached so 0 black-frame tick gaps exist), running **Apple Neural Engine `Vision` Full-Bleed Ken Burns Choreography (`4%–12%` calm travel + `1.5–2.5s` steady landing hold) & Restrained Cinema Transitions (`agvs_core.still_choreography`, Article IV)** (`85%+` beat-aligned hard cuts, handle-safe `film_dissolve` / `cross_dissolve` on temporal/still boundaries, subtle `light_leak` strictly on rare historical flashbacks, and closing `<= 0.8s` `dip_to_black` after `>= 4.5s` outro hold—zero cheesy `push`/`slide`/`soft_wipe` wipes and max one focal overlay on screen at a time).
2. **Autonomous Closed-Loop Multimodal QA Critic (`agvs_core.qa_critic` — Mandatory Before Human Sign-Off):**
   - **BEFORE** opening the timeline for human review or pausing at the Pre-Render Gate, run `run_autonomous_timeline_qa(project_dir, max_iterations=3)` (via `build_timeline.py --qa-loop` or `./.venv/bin/python -m agvs_core.qa_critic "04_Project_Catalog/YEAR/<project_name>"`):
     1. **Fast 720p Full-Audio Review Proxy:** Renders `1280x720` (`h264_videotoolbox`, 30fps, full mixed broadcast audio `full_audio_<lang>.m4a`/`.wav`) to `~/Movies/Cache_And_Previews/<project_name>_qa_proxy.mp4`.
     2. **Deterministic `0`-Token Broadcast Audit (`ffprobe`/`ffmpeg` + Spec/Manifest):** Fails (`P0`/`P1` `QADefect`) on any HEVC/H.264 decode or datamosh error, trailing `blackdetect` frames / audio > video duration / `< 4.5s` outro hold, `A1` RMS wind jumps `> 9 dB` / BGM duck gaps `< 2.5s`, uncaptioned foreign `whisper-cli` `A1` speech or vector-shrunk `V3` cards (`max_chars_per_page <= 48`, 2-line `60pt Crimson` + `76pt Espresso Bold` hierarchy), VO-to-telemetry sprint peak drift `> 3.0s`, `< 2.0s` downward flash cuts, duplicate source time-ranges across cuts/`dual_cam_composites`/bookends, mid-word `A1` cut chops, missing split-screen labels (`HB · LOCKED` / `WIDE · LEAN`), or `> 6` outro credit bullets.
     3. **Cold-Eyes Gemini 4 Carbon Multimodal Video+Audio Critic:** Uploads `<project_name>_qa_proxy.mp4` via `google-genai` Files API (polling until `ACTIVE` and deleting the remote file in `finally`) and runs a fresh, zero-history **Gemini 4 Carbon** adversarial QC review (`response_schema=QAReport`) inspecting every second of video and audio for sideways/upside-down camera orientation, fingers/gravel lens occlusion, datamosh smears, flash cuts, badge collisions, duplicate shots, mid-word chops, wind roar, missing bilingual cards, VO-to-action lag, **strained/windy solo `A1` effort mismatches over calm visuals (`strained_or_windy_a1_effort_mismatch`), and out-of-context orphan `A1` phrases (`orphan_out_of_context_utterance`, self-healed via `demote_a1_dialog`)**.
     4. **Self-Healing Patch Loop (`max_iterations=3`):** Automatically patches `timeline_spec.json` (`apply_qa_patches_to_timeline_spec`) and rebuilds `.fcproj` + audio mixes + 720p proxy for up to `max_iterations=3` passes until **`P0 == 0` and `P1 == 0`**, saving the full multi-pass audit trail and verification table to `04_Project_Catalog/YEAR/<project_name>/qa_audit_report.md`.
   - **Never interrupt or notify the user until `P0 == 0` and `P1 == 0`!** Only proceed to Steps 5.3–5.4 once `P0 == 0` and `P1 == 0` are verified and `qa_audit_report.md` is written.
3. **Open Verified `.fcproj` Live in FilmCraft GUI (`filmcraft_gui` Semaphore-Aware):** Once `P0 == 0` and `P1 == 0`, `build_timeline.py` loads the verified `.fcproj` into `FilmCraft.app`—automatically deferring the live GUI switch if a parallel chat currently holds `gpu_render` so concurrent exports are never interrupted.
4. **🛑 MANDATORY PRE-RENDER GATE (Interactive Default) vs. Unattended Overnight Multi-Chat Mode (`agvs-semaphore`):**
   - **Interactive Default (FilmCraft Scrub + Cockpit Part 2 Publishing Matrix):** **STOP HERE** before running `--render-export` (strictly after `run_autonomous_timeline_qa` verifies `P0 == 0` and `P1 == 0` with `qa_audit_report.md` saved), generate `thumbnail*.jpg`, populate `<ArtifactDir>/<project>_cockpit_part2.html` via `./.venv/bin/agvs-cockpit --spec "04_Project_Catalog/YEAR/<project_name>/cockpit_spec.json" --stage publish --html-out "<ArtifactDir>/<project>_cockpit_part2.html"` (featuring the 4-Surface Title Synchronizer, click-to-zoom `EN`/`RU` thumbnails, `EN / UA / RU` default CC subtitles + one-off `ES`/`TR`/`+ISO` toggles, and Orthogonal Per-Platform Columns with `+ Add Column` for one-offs like `YouTube ES`), and ask Alexander:
     *"Timeline `.fcproj` is built, verified by the Autonomous Multimodal QA Critic (`P0=0, P1=0` — see `qa_audit_report.md`), and loaded in FilmCraft! Please scrub it in FilmCraft and pick your final title, CC subtitles, and platform settings in **Cockpit Part 2** (`<project>_cockpit_part2.html`)—then paste the Part 2 recipe (or say **'OK to render'**) to export and publish."*
   - **Unattended Overnight / Multi-Chat Batch Exception:** Whenever Alexander explicitly authorizes *"make, render, and publish"* (or *"render after QA / before morning"*) upfront across `1` or `> 1` simultaneous chats, proceed straight through Step 6 (`--render-export --no-open-gui`) and publishing (`/publish-youtube` as `unlisted` + `./.venv/bin/agvs-release-queue enqueue` + `/publish-flickr`) **without pausing**. All parallel chats coordinate automatically in strict FIFO order via `agvs_core.concurrency` (`gpu_render`, `network_upload`, `filmcraft_gui`, `lightroom_catalog`, `archive_ledger`) and `agvs_core.release_pacing`!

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
