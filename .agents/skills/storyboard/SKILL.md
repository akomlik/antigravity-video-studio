---
name: storyboard
description: Stage 0 Collaborative Storyboard creator and refiner. Converts HEIC to JPG, generates video proxy thumbnails, inspects all clips/photos/YouTube links, creates or updates Storyboard.md (including Section 5: Production & YouTube Publishing Spec with localization & composite thumbnail settings), asks the user to refine the story, and automatically harvests new people, places, and memories into my_digital_brain.md.
---

# Stage 0: Collaborative Storyboard.md Co-Creator & Memory Harvester (`/storyboard`)

## Purpose
Use this skill as the **first step** on any folder in `~/Movies/YEAR/` (or whenever Alexander drops a 3-to-5-line draft, adds new `.HEIC` photos, YouTube links, or `.gpx` telemetry).

## Quick-Start User Draft Format (What Alexander Can Provide)
Alexander only needs to write a few rough lines in `Storyboard.md` (or in chat), for example:
```markdown
Ride escorting Nina to Bellevue Zumba, then 21.5 mi coastal loop around Pollença Bay.
At the tennis court gate Nina spotted my blue Reynolds front brake pad that fell on the ground!
Added IMG_8777.HEIC (pad on ground) and IMG_8775.HEIC (pad seated in Dura-Ace caliper).
Include 5s of Nina's Zumba video (https://www.youtube.com/watch?v=fGveL-nza0E).
Publish: option_b (all 3 locales: EN Private + UA/RU Unlisted).
Thumbnail: "SAVED AT THE GATE" with selfie + brake caliper cutout.
```

## Unified Frontier Co-Creation Architecture (Google AI Ultra)

With **Google AI Ultra (`Gemini 4 Carbon / Argon`)**, run the entire Stage 0 co-creation flow end-to-end on the frontier model without manual Flash/Argon toggling:
- **Phase 1: Mechanical Ingest & Scaffold (`agvs_core.ingest_sync` + `ranger_sync` v0.2):**
  Runs all deterministic pre-flight & ingest tools: validates BleeqUP physical/QuickTime-atom continuity, converts `.HEIC` $\rightarrow$ `.jpg`, extracts `.proxies/` 640px thumbnails & contact strips, parses Garmin `.gpx` telemetry (`>= 40m` grade smoothing + ride-date GPX selection), and synchronizes `Storyboard.md` non-destructively.
- **Phase 2: Creative Director Polish & Memory Weaving (`Gemini 4 Carbon / Argon`):**
  Reads `my_digital_brain.md`, examines key thumbnails and `.lrcat` route flashbacks, weaves emotional callbacks, tightens the narrative arc around a single Controlling Idea (`Сверхзадача`), scripts punchy trilingual voice-overs, and designs the composite thumbnail.

## Execution Sequence
1. **Pass 1 — Automated Prep, Proxy Extraction & Mandatory Visual Landmark GPX Anchoring:** Run `ingest_and_sync_media.py` on the target folder (passing `--skip-bleequp-sync` if BleeqUP files were already fixed, and `--gpx-anchor "CLIP@SEC=LAT,LON:LABEL"` for unmistakable visual landmarks in `*_head.jpg` / `*_strip.jpg` so camera clock alignment and `src_in=0.0` landmark openings are verified right at ingest before `Storyboard.md` is authored):
   ```bash
   python3 ./.agents/skills/ingest-media/scripts/ingest_and_sync_media.py --project-dir "<path_to_folder>" --genre auto \
     --gpx-anchor "VIDEO_xxx.MP4@0.0=39.750113,3.163671:Landmark description"
   ```
   *(Converts `.HEIC` to `.jpg`, extracts 640px `t=0.1s` `*_head.jpg` + `25%` `*_thumb.jpg` + `3x2` `*_strip.jpg` proxies into `.proxies/`, verifies `visual_gpx_anchors` against GPX telemetry in Imperial (`mi`, `ft`, `mph`) & Metric, and creates the baseline `Storyboard.md`).*

1b. **Pass 1b — GPX Geospatial Flashback Discovery & Strava + Garmin `.FIT` Segment Intelligence:**
   If a `.gpx` file is present in the project folder and `lightroom_catalog_dir` is configured in `studio.conf`:
   ```bash
   python3 ./.agents/skills/storyboard/scripts/find_gpx_flashbacks.py --project-dir "<path_to_folder>" --extract-previews
   ~/.local/share/bio-observability/.venv/bin/python ./agvs_core/strava_intel.py --match-project "<path_to_folder>"
   ```
   *(Scans the active Adobe Lightroom Classic catalog along the ride/hike route in < 3s, AND queries `strava-personal` / `agvs_core.strava_intel` to pair every notable Strava segment effort—All-Time PRs, 2nd/3rd medals, Post-2022 Era PRs, lifetime attempt counts, `verified_weather` from `-- myWindsock.com Report --` (NEVER use sun-heated Garmin `<atemp>` / `average_temp`!), and fused Garmin Edge 1040 `.FIT` Firstbeat Stamina `start% -> end%`—directly to `VIDEO_*.MP4` `[src_in, src_out]` timecodes! If a chosen Lightroom flashback only exists in `.lrcat` as an un-exported RAW `.PEF`/`.DNG` or Develop-adjusted `.HEIC`, run `find_gpx_flashbacks.py --project-dir "<path_to_folder>" --stage-mcp-id <image_id>` or `stage_developed_photo_via_mcp` to render a developed 4K sRGB JPEG into `<path_to_folder>/archival/` via `lightroom-mcp`).*

2. **Phase 2 — Creative Storyboard Polish, Ruthless Curation & Memory Weaving (`Gemini 4 Carbon / Argon`):**
   - **Article I POV Head-Turn Research & Ruthless Curation Law:** Audit dense (`<= 5s`) contact strips for POV clips and read every non-calibration mid-ride `IMG_*.JPG` still, reverse-geocoding head-turns via OpenStreetMap bounding-box geometries so you know exact trail/park/landmark names—**then ruthlessly curate ONLY the top 15–25% of shots that advance the single Controlling Idea (`Сверхзадача`)!** Never turn the film into a tour-bus inventory narrating every creek bed, parking lot, or casual roadside glance.
   - **Article II Live Speech Silence-Valley Verification Law:** For every clip featuring live human speech (`A1`), verify spoken start/end timestamps via `whisper-cli` + silence valleys (`0.25s` pre-roll, `0.50–0.85s` tail decay hold or L-cut audio overhang—never guess speech cut durations from visual proxy frames!). Cap total `A4` Voice-Over coverage at `<= 55%` and schedule `2–3` genuine `15–40s` VO-free 4K musical swells.
   - **Article III Continuous Multi-Minute Roll Mining, Reveal Hold & Peak-Speed/Power Rule:** Because on-bike cameras roll continuously for `5–20+ minutes`, for all video clips `>= 12s` NEVER default blindly to clip starts (`src_in: 0.0` or `5.0`) and never judge a multi-minute clip solely by clip-start `speed_mph` / `power_w`. Mine `continuous_roll_anchors`, `subclips`, and `landmarks` in `project_manifest.json` (`mine_continuous_roll_subclip_anchors`) using **4 high-signal anchors**: **(a)** `whisper-cli` live speech / spoken *"voice-bookmark"* windows, **(b)** `editorial.max_power_w` (`@ max_power_offset_s`) and `editorial.max_speed_mph` (`@ max_speed_offset_s`) peaks, **(c)** `>= 3.0s` lateral Rover head-turns, and **(d)** synchronized `multi_camera_overlaps` 180-degree reverse-angle handoffs (`src_in_B = src_out_A - offset_b_minus_a_s`, strictly monotonic time, zero time-rewinds). Preserve `2.0–3.5s` post-reveal landing holds on tilt/pan/wipe reveals, and give named landmarks at least `3.0–4.0s` visual dwell time.
   - **Article XIX 3-Camera Roles, Matched 4-Hour Storage, Safety Guardrails & All-Camera Diegetic Music Scan:**
     - **DJI Osmo Action 5 Pro (`128 GB` SanDisk Extreme + `47 GB` internal = `~3h 58m` matched to battery, `4K30 10-bit`, `RockSteady ON`):** Default on-bike FOV is **`Wide`** (`Ultra-Wide` for tight rear-peloton drafting or fast twisty descents; `Standard (Dewarp)` indoors/architecture). Stays bolted on the bike in **(a) Forward Under-Garmin (`83 mm` Cestbon Blendr)** or **(b) Rear-Facing Under-Saddle / Seat-Tube (`DJI Osmo Flexible Mount`)** tracking Nina or peloton riders behind. **Strict Safety Rule:** NEVER suggest detaching the inverted under-Garmin magnetic clip while riding! **Stopped Group-Café `OsmoAudio` Exception:** Popping Action 5 Pro off the bike *after stopping* (e.g., noisy PCH group café stop) captures instant wireless table banter because `DJI Mic Mini` (`TX1`/`TX2`) is already paired directly via `OsmoAudio`.
     - **BleeqUP Rover (`64 GB` onboard + helmet `Power Plus` battery pack, `Wind Reduction: OFF`):** Primary forward eye-level POV and `3.5s` lateral head-turn camera—especially when Action 5 Pro is mounted rear-facing under the saddle (skip `rover_unstabilized_raw: true` `mp42` `>60 Mbps` clips unless stabilized).
     - **iPhone 15 Pro + `CAMOLO MG-05` MagSafe Pocket Tripod:** Primary off-bike sightseeing/dinner camera, rolling 1-hand jersey-pocket camera for downward pedal/wheel/shadow cutaways, and tabletop/wall 3rd-person group camera (putting Alexander *in* group shots; pairs with `DJI Mic Mini` USB-C `RX` at dial `0` for planned 2-person off-bike dialogues).
     - Check `companion_wav_backup` (`DJI_*_D.WAV`) on 2-person off-bike talks if Mic Mini under-recorded the second speaker, **always scan diegetic music (`agvs_core.rover_music_sync`) across `VIDEO_*.MP4`, `DJI_*.MP4` Stream `0:a:0` (`#0:1` wireless chin Mic Mini + wind bandpass—strictly excluding `DJI_*_D.WAV`), and `iPhone IMG_*.MOV` venue scenes**, and verify hood/aero-bar clearance on any bike other than the calibrated **`2021 Trek Émonda SLR 9 Di2`**.
   - Cross-reference `./my_digital_brain.md` to identify emotional flashbacks, past trips, recurring people (Nina, cycling companions), or gear lore.
   - **Upfront "Controlling Idea" (`Сверхзадача`) Alignment Gate:** Before writing the full scene map, present 2–3 candidate **Controlling Ideas** via `ask_question` (*"What single emotional takeaway should this film build toward?"*). Once chosen, keep **1 Primary Narrative Spine + at most 1–2 supporting flashbacks**; bank any tangential memories into `my_digital_brain.md` for future rides so the film never feels over-stuffed.
   - **Character Identification Plan ("Who's Who in the Frame"):** List every named person appearing on camera and specify their **First-Appearance Character Callout Badge** (`name`, `role/relationship`, `timestamp_s`, and `position`) so outside viewers immediately know who is who.
   - Polish `<path_to_folder>/Storyboard.md` AND copy it to `04_Project_Catalog/YEAR/<project_name>/Storyboard.md` with **5 structured sections**:
     - **Section 1: Story Overview, Title Options & Multi-Phase Music Plan:**
       - Imperial + Metric ride/trip summary and Controlling Idea (`Сверхзадача`).
       - **Title Options (Strict Mobile-Safe Length Law — `<= 60` Chars Target / `65` Max!):** Put a crisp `45–60` char hook-first title under `* **Primary (Hook-First / YouTube):**` (strictly `<= 65` chars for `EN`/`UA`/`RU`, `<= 52` chars for synced Strava titles, zero date prefixes or 90-char laundry lists), followed by `* **Alt 1 (Route & Highlights):**`, and `* **Archival (Catalog Index):** YYYY-MM-DD · ...`.
       - **Multi-Phase Music Plan (Article VI Non-Reuse & Content-ID Law):** Exclude every track previously used across `04_Project_Catalog/`, sourcing fresh tracks via **Epidemic Sound MCP (`agvs_core.epidemic_sound`, including `--similar` & 4-stems)**, CreatorMix (`fetch_creatormix_catalog.py`), or safe `personal_music/` (strictly excluding Content ID globally blocking artists: AC/DC, Led Zeppelin, Eagles / Don Henley, Beatles, Pink Floyd, Metallica, Prince).
     - **Section 2: Scene-by-Scene Visual & Audio Map** (`Scene 00` -> `Scene N` chronological breakdown with exact timecodes, `V1` full-bleed Ken Burns stills & 4K cuts, `V2` badges/GPX corner maps, `V4` telemetry HUD, `A1` live dialog boost, and `A4` voiceover cues).
     - **Section 3: Archival Memory & Brain Links** (cross-era links to past years, Lightroom flashbacks, or key people from `my_digital_brain.md`).
     - **Section 4: Multi-Language Voice-Over & Subtitle Scripts (`EN`, `UA`, `RU`, etc.)** (always using ISO code `ua` for Ukrainian locally).
       - **Universal Unit Law:** Spoken voiceover and subtitle tracks in **English (`EN`)** strictly use **Imperial units** (`miles`, `feet`, `mph`). **ANY and ALL non-English languages** (`UA`, `RU`, `ES`, `DE`, `FR`, `IT`, etc.) MUST strictly use **Metric units** (`kilometers`, `meters`, `km/h`, `°C`). Virtually every country in Europe and outside the US operates on metric; never use miles or feet in non-English voiceovers or subtitles!
     - **Section 5: Production & YouTube Publishing Spec (Tuning Knobs)** — YAML block capturing:
       - `units`: `imperial_for_en_metric_for_all_others` (`mi/ft/mph` for EN; `km/m/kmh` for all non-English)
       - `burned_in_titles`: `false` (default, so 4K video stays clean and never collides with YouTube CC subtitles)
       - `gpx_corner_map` (`top_right`, `26%` width) & `gpx_telemetry_hud` (`auto` — shown on cycling rides when `rolling_speed_mph >= 4.0` OR `rolling_speed_mph >= 2.2` with `>= 75W` power or `>= 3.0%` grade; suppressed when walking the bike at stops or on stills)
       - `low_res_broll_mode`: `pip_card` (`65%` centered card over blurred `16:9` backdrop for `< 720p` clips)
       - `audio_mix`: `voiceover_persona: "$GEMINI_VOICE_ID"`, `live_dialog_boost: auto`, `bgm_riding_midrange_rms_db: -16.0` (`180 Hz` midrange RMS, capped at `-15.5 LUFS` / `-1.5 dBFS` peak, `+1.5 dB` mellow offset + `1.8 kHz` presence EQ), `bgm_duck_db: 11.5` (smooth `11.0–12.5 dB` duck to `~ -27.5 LUFS` under speech), `pip_broll_music_db: -6.5`
       - `agvs_bookends`: Signature AGVS starting postcard and finishing credits bookends (`enabled: true`, `intro_duration_s: 3.5`, `outro_duration_s: 4.5`, `studio_motto`, `location_badge`, `cast_credits`, `steed_credit`, `fuel_sponsors`).
       - `default_privacy`: `"unlisted"` (default for all uploads to allow immediate comments, previews, and language switchers without public feed spam)
       - `youtube_publishing.publishing_mode`:
         - `option_a` (Recommended Default): 1 clean 4K master (`unlisted`) with matching voiceover + localized `EN`/`UA`/`RU` titles, descriptions & `.srt` subtitles (`captions.en.srt`, `captions.ua.srt`, `captions.ru.srt`). Concentrates views on 1 video while serving multi-lingual audiences via YouTube CC.
         - `en_only`: 1 English 4K video (`unlisted`) with `captions.en.srt`.
         - `option_b`: Special Occasions Only — 3 separate 4K video uploads (EN Master `unlisted` + UA/RU unlisted voiced editions). Always requires explicit confirmation before upload!
       - `thumbnail`: `style: composite_ai` (`headline_text`, `hero_image`, `prop_cutout`) modeled after YouTube Studio's "Ask Suggestions" composite layout.
       - `ai_creative_artifacts`: Propose 2–3 **100% Native Studio AI Creative Candidates** (zero BleeqUP app dependency!) generated via `.agents/skills/storyboard/scripts/generate_ai_creative_assets.py` (`agvs_core.ai_creative`) and `.agents/skills/restore-photos/scripts/run_photo_restore.py` (`agvs_core.photo_restore` / `agvs-restore`, model configured in `studio.conf` -> `models.image_restore`):
         - **`memory_dissolve` & `living_parallax` (Stage 0.5 Archival B&W Scan Restoration):** Whenever a project weaves historical B&W film scans (`1975+` photography, `1980–1984` university classmates, October 2023 Reunion flashbacks), propose `archival_treatment: "memory_dissolve"` (holds authentic original B&W for `~30%`, smoothly cross-dissolves `1.0s` into the face-locked restored color twin—reusing `<stem>-NN.jpg` from `AGVSRestore.lrplugin` / Photoshop automatically if already approved in Lightroom!) or `"living_parallax"` (2.5D layer-decomposed `+4.5%` foreground / `+2.0%` background drift without face warping), plus optional `outpaint_16x9: true` and `era_hint`.
         - **`conceptual_illustration` (Warm Vintage Editorial Illustration for Missing-Camera Story Beats):** Whenever narration describes an anecdote or explainer where no camera was rolling (e.g., a forgotten jacket on a plane, student dorm memory, physiological/wattage cutaway), NEVER synthesize fake photorealistic footage of Alexander; instead propose `agvs-restore illustrate` / `conceptual_illustration` anchored to our `#F2ECE1` Warm Mediterranean Parchment & `#B83A2A` Postmark Crimson palette (`AGVS ILLUSTRATED RECONSTRUCTION` corner stamp, zero long English-only paragraphs so `0.2s` `universal_4k_remux` stays intact).
         - **`paint_morph` (Artistic Painting $\leftrightarrow$ Reality Morph):** Synthesizes a `16:9` impasto oil painting, watercolor, or anime twin from any raw photo/video frame and melts it seamlessly into the real shot (ideal for cold opens or poetic endings).
         - **`fpv_drone` (Native 3rd-Person Multi-POV Tracking — Per-Ride Photo Reference + 4 POV Templates):** Uses the photo of Alexander with his bike taken on that day's ride (`--rider-ref <IMG_*.jpg>`, never hardcoded since kit and bike change ride to ride!) + a raw POV road clip (`--source <VIDEO_*.MP4>`), and lets Alexander choose from **4 POV Templates** (`crane_above_to_behind`, `side_tracking`, `low_rear_chase`, `front_lead`) or a **Custom Prompt** (`--viewpoint custom --prompt "..."`).
         - **`living_memory` (Living Archival Photograph):** Animates historical Lightroom photos (`P110*.jpg`, 1975+ B&W film scans) into warm 5.0s living memories (e.g., turning and clinking wine glasses).
3. **Step 3 (Automatic Memory Harvesting into `my_digital_brain.md`):**
   - Append any new people, companions, recurring gear/wardrobe, or cross-year links into `./my_digital_brain.md`.
4. **Step 4 (Interactive Co-Design Prompt & AI Creative Artifact Selection):**
   - Present the updated `Storyboard.md` (highlighting the Scene Map, characters, proposed Thumbnail, and candidate **AI Creative Artifacts**) and use `ask_question` to let Alexander select which AI-generated artifacts (if any) to synthesize and weave into the timeline before running `/build-timeline`.
