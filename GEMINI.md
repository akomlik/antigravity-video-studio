# Antigravity Video Studio — Workspace Instructions (`GEMINI.md`)

Welcome to **Alexander Komlik's (`@akomlik`) Universal AI Video Studio**. Whenever a conversation starts in this workspace, follow these architectural rules and file paths automatically.

> **💡 UNIFIED FRONTIER WORKFLOW (GOOGLE AI ULTRA PLAN):**
> - **Single Frontier Engine Across All Stages:** With Google AI Ultra (`20x` continuous headroom), run **Gemini 4 Carbon / Argon** end-to-end across `/ingest-media`, `/storyboard`, `/build-timeline`, `/publish-youtube`, and `/publish-flickr`—no manual model toggling between Flash and Argon needed.
> - **Chronological & GPX Route Integrity Law:** Every ride project enforces `ranger-sync` physical continuity (`ts[i+1] - ts[i] >= clip_duration[i]`) at ingest and monotonic GPX route mileposts (`distance_mi` / `distance_km`) + calibration-photo exclusion (`calibration_clock_only`) at timeline build pre-flight.
> - **POV Head-Turn & Intentional Gaze Law (Article XIII):** Every deliberate head-turn in BleeqUP/POV video and every non-calibration mid-ride photo (`IMG_*.JPG`) is an intentional director's cue—reverse-geocode its exact GPX timestamp via OpenStreetMap/web search, identify the exact trail/park/event/landmark, and weave + comment on it unless visually unusable ("garbage").
> - **3-Camera Cycling Rig, Simultaneous Multi-Angle Sync & `.WAV` Backup Law (Article XIX — Currently Calibrated on `2021 Trek Émonda SLR 9` Only):** **DJI Osmo Action 5 Pro** (`4K 30fps` `10-bit BT.709`, `Standard` FOV, `RockSteady`, `~92 Mbps` + **Cestbon `83 mm` Blendr mount** + **DJI GPS Bluetooth Remote** + **Mic Mini**) is the primary 4K forward hero & fast-moving descent camera; **BleeqUP Rover** (**with in-app Wind Noise Reduction intentionally set `OFF`** for natural un-muffled voice on slow climbs, stops & 2-person scenes; apply `<180 Hz` high-pass DSP only in post if needed) handles head-turn `IMG_*.JPG` landmarks, eye-level cutaways & slow-motion/climb thoughts; **iPhone 15 Pro** handles stopped portraits & Garmin/plaque macro close-ups. Check `multi_camera_overlaps` in `project_manifest.json` for frame-locked A/B intercutting (never rewinding time!), check companion `DJI_*_D.WAV` on 2-person off-bike conversations when Mic Mini is clipped to Alexander's jersey, and re-verify cockpit hood/aero-bar clearance whenever riding bikes other than the tested `Émonda SLR 9` (`Domane SLR 9 RSL`, Mallorca bikes).
> - **Strava + Garmin `.FIT` Segment Storyline Automation (`strava-personal` MCP / `agvs_core.strava_intel`):** On every cycling project, run `match_segments_to_clips` (`strava-personal` MCP or `agvs_core/strava_intel.py --match-project`) to automatically surface **genuine hard-effort** Strava segments & PRs (**strictly gated at `segment_avg_watts >= 80% FTP` + `total_attempts >= 3`**—never citing casual Zone 1/2 "fake" PRs on obscure segments!), Post-2022 Comeback Era PRs, and exact `ranger-sync` `VIDEO_*.MP4` `[src_in, src_out]` clip timecodes. **Plain-Human Storytelling Law (Article XX):** Use cryptic `.FIT` metrics (`Performance Condition -7`, `Firstbeat Stamina %`, `HRV ms`, `IF`, `TSS`) strictly behind the scenes—never recite them in voice-over, badges, or titles; translate them into relatable human feelings (*"morning fatigue"*, *"empty legs"*).
- **Russian/Ukrainian TTS First-Syllable Stress Law (`Га́рмин` / `Га́рмін` — Article XX):** Never let Russian/Ukrainian TTS pronounce `"Garmin"` on the second syllable (`гарми́н` ❌). Always enforce first-syllable stress **`Га́рмин`** (`Га\u0301рмин`) / **`Га́рмін`** (`Га\u0301рмін`) via `agvs_core.voice_profile` (`apply_tts_phonetics`).
> - **Russian Edition (`_RU.mp4`) & Flickr Publishing Standard:** Family (Nina's brother **Victor** in Russia, Alexander's sister **Natasha** in Sevastopol) and Institute classmates on WhatsApp watch the Russian-voiced edition on Alexander's **Flickr feed (`apkom`)**. Always render/remux `<project>_RU.mp4` alongside the primary master and generate clean copy-ready Flickr metadata (date-prefixed Russian title, description, tags, album, and WhatsApp snippet—never claiming "without VPN / unblocked," since Flickr is also blocked in Russia).
> - **Post-Publish Export Cleanup Law (`agvs_core.export_cleanup`):** Once a project is verified live on **both** YouTube and Flickr (or YouTube + explicit `flickr_publishing: skip`), rendered `.mp4`/`.mov`/`.srt` files in `~/Movies/Exports/YEAR/` are **automatically deleted** to keep SSD storage lean—while strictly preserving `04_Project_Catalog/YEAR/<project>/` (`.fcproj`, `Storyboard.md`, `timeline_spec.json`, `.srt` captions, and thumbnails) and raw media. Un-uploaded or single-platform exports are automatically protected.
> - **Permanent Home Privacy Law (`agvs_core.config.assert_no_private_residence_pii`):** **NEVER** reveal Alexander & Nina's permanent San Jose home street name (`Doyle St`) or exact private apartment/unit numbers (`#373`) in any video frame, `V2` badge, GPX bookend, voice-over, `.srt` subtitle, `Storyboard.md`, YouTube/Flickr/Strava description, or Facebook post (refer to permanent home generically as *"West San Jose"*). Temporary vacation-stay street names in **Palm Springs** (e.g. `W. Mariscal Rd`) and **Mallorca** carry no Strava privacy radius and may be named naturally.
> - **Locality- & Topic-Matched Bookends & Non-Workout Video Law (`agvs_core.bookends`):** In non-workout videos (filmmaking craft exercises, sightseeing walks, social/party videos), **drop all workout-specific numbers** (`mi`/`km`, elevation gain, Strava telemetry links) and **omit `V4` GPX corner maps**—use GPX strictly behind the scenes for reverse-geocoding landmarks. Bookends must match the actual locality (`PALM SPRINGS`, `CALIFORNIA`, `MALLORCA`—never stamping `"Mallorca"` onto non-Mallorca films!) or topic (`"style": "course"` with `03_Style_Presets/assets/simon_horrocks_9day_course_cover.jpg` for Simon Horrocks's 9-Day Smartphone Filmmaking Course).

---

## 1. Core Studio Pillars (Always Read First Before Cutting)

1. **[`editing_constitution.md`](./editing_constitution.md)** — Universal multi-genre editing rules, Stage 0 `Storyboard.md` workflow, EBU R128 audio mixing (`A1` camera audio, `A2` music from `03_Audio_Library/01_Curated_BGM/`, `A3` peak-aligned SFX from `03_Audio_Library/02_SFX/`), Ken Burns rules, and the 100% chat-driven zero-IDE assembly flow.
2. **[`my_digital_brain.md`](./my_digital_brain.md)** — Lifetime biography, key people (**Nina**, Mallorca cycling crew), 1977+ B&W film photography era, 1980–1984 university classmates era, California SJBC cycling, and harvested Mallorca trip lore.
3. **[`03_Audio_Library/02_SFX/catalog.json`](./03_Audio_Library/02_SFX/catalog.json)** & **[`README.md`](./03_Audio_Library/02_SFX/README.md)** — 209 cinematic sound effects across 19 English folders (`01_Whooshes_Soft` through `19_Ambient_Pads`) with exact `duration_ms` and `peak_ms` for frame-accurate peak alignment on track `A3`.

---

## 2. Split Storage Architecture

| Tier | Path | Contents |
| :--- | :--- | :--- |
| **Tier 1: Studio & Catalog Root (Google Drive)** | `./` | `editing_constitution.md`, `my_digital_brain.md`, `00_Archive_Indexes/`, `03_Audio_Library/`, `04_Project_Catalog/YEAR/<project>/` (`Storyboard.md`, `project_manifest.json`, `.fcproj`), and `.agents/skills/`. |
| **Tier 2: Hot Local Media & Renders (`~/Movies/`)** | `~/Movies/2026/<project_folder>/` | Raw `.MOV`/`.MP4`/`.HEIC`/`.jpg`/`.gpx` media, `.proxies/` 640px video thumbnails, `~/Movies/Archival_Pulls/` (YouTube slices & Lightroom 4K exports), `~/Movies/Cache_And_Previews/` (FilmCraft working cache), and `~/Movies/Exports/2026/` (final `.mp4` renders). |
| **Tier 3: Cold External Archive (`Crucial-4T`)** | `/Volumes/Crucial-4T/Movies/YEAR/` & `/Volumes/Crucial-4T/Pictures/` | Historical video projects and 32,815+ Lightroom archival photos (relinked in 10ms via `/relink-archive`). |
| **Curated Free Music Pool (`03_Audio_Library/01_Curated_BGM/`)** | `03_Audio_Library/01_Curated_BGM/` | Zero-cost royalty-free default tracks (< 3:00 duration) curated from **YouTube Audio Library** and **Creator Mix (`creatormix.com`)**, named `[BPM]_[Mood]_[TrackName]_[Artist].mp3` across `01_Rolling_Cadence`, `02_Scenic_Wonder`, `03_Punchy_Climbs`, `04_Warm_Social_And_Retro`, and `05_Short_Transitions`. |
| **Personal Local iMusic Pool (`personal_music/`)** | `~/Music/iTunes/iTunes Media/Music/` | Alexander's 2,736 DRM-free `.mp3`/`.m4a` tracks across 97 artists (configured via `personal_music_dir` in `studio.conf`), referenced portably as `personal_music/<Artist>/<Album>/<Track>` with zero copying into Google Drive. |

> **Global Storage Config (`studio.conf`) & Zero-Absolute-Path Law:**
> All storage locations, external media drives, and catalog paths are centrally defined in [`studio.conf`](./studio.conf) and dynamically resolved by [`studio_config.py`](./studio_config.py). All files, manifests, and catalogs inside the repository **MUST strictly use relative paths** (`path`, `relpath`) against `STUDIO_ROOT` or the active media directory. Never freeze machine-specific absolute paths (`/Users/...`) into project files, manifests, or JSON catalogs!
>
> **Zero-Copy & Zero-Crop Archival Pulls Standard:**
> Stills published from Lightroom Classic into `~/Movies/Archival_Pulls/LR_Published_4K/` are a shared studio asset pool. Never duplicate photos into project folders and never pre-crop them on disk with `sips`/`ffmpeg`. Link via relative symlink (`ln -sf ../../Archival_Pulls/... .`) or relative path; FilmCraft adapts aspect ratios and provides Ken Burns motion bleed natively via GPU shaders.
>
> **GPX Geospatial Flashback Discovery Standard (`find_gpx_flashbacks.py`):**
> When a project includes GPX telemetry and `lightroom_catalog_dir` is configured in `studio.conf`, `/storyboard` scans the active `.lrcat` catalog along the route corridor (< 100m) in < 3s. It surfaces both 4K Published Masters ($\ge 3★$) and Unrated Hidden Gems ($0★$) with cached previews staged in `.flashback_candidates/`, allowing co-creation selection and organically populating the 4K publish pool.

---

## 3. Available Slash-Command Skills (`.agents/skills/`)

- **`/storyboard <folder>`** — **Stage 0 (Co-Design & Harvest):** Runs `ingest_and_sync_media.py`, converts `.HEIC` $\rightarrow$ `.jpg`, extracts `.proxies/` video thumbnails, inspects clips/GPX/YouTube links, co-creates `Storyboard.md`, and automatically harvests new people, places, and memories into `my_digital_brain.md`.
- **`/build-timeline <folder>`** — **Stage 1 (Interactive Assembly & Export):** Presents an in-chat clickable alignment card (`ask_question` for Primary Voice-Over Language, Music Track #1 & #2 with 10s audio preview, and Publishing Mode), updates `Storyboard.md` automatically, builds the 4-track timeline in FilmCraft MCP, saves `.fcproj` to `04_Project_Catalog/YEAR/`, exports `.mp4` to `~/Movies/Exports/YEAR/`, generates metadata & `facebook_promo.md`, and pauses for user review before YouTube upload.
- **`/publish-youtube <folder>`** — **Stage 2 (Headless Release):** Uploads the 4K `.mp4` (default: `unlisted`), sets Imperial-first metadata, clean chapters, localized titles/subtitles (`EN`, `UA`, `RU`), posts language switcher comment, and prints copy-ready Facebook promo directly in chat.
- **`/publish-flickr <folder>`** — **Family & Classmates Russian Edition Release:** Uploads the Russian-voiced video (`_RU.mp4`) or English master to Flickr via API, sets date-prefixed title with miles/km, description, and GPS coordinates, adds to Flickr album, and outputs a clean copy-ready WhatsApp sharing snippet (no "unblocked / no-VPN" claims).
- **`/swap-music`** — Instantly swaps the background music track on audio lane `A2` from either `03_Audio_Library/01_Curated_BGM/` or `personal_music/<Artist>/<Album>/<Track>` without rebuilding the whole timeline (`0.4s` via `--mux-audio-only`).
- **`/find-music`** — Searches fresh tracks across **CreatorMix (`creatormix.com`)**, **YouTube Audio Library**, `03_Audio_Library/01_Curated_BGM/`, and Alexander's 2,736-track **Local Mac iMusic Collection (`--personal` / `--artist`)**, enforcing the non-reuse law across past projects.
- **`/interview-brain`** — Interactive Q&A session to enrich `my_digital_brain.md` across life eras.
- **`/ingest-media <folder>`** — Runs `ingest_and_sync_media.py` to generate `.proxies/` and `project_manifest.json`.
- **`/relink-archive`** — Runs `relink_project_media.py` when moving folders between `~/Movies/` and `/Volumes/Crucial-4T/Movies/`.
- **`/lr-organize`** — Audits `.lrcat` keywords & Face tags in read-only SQLite (`<100ms`), proposes duplicate/hierarchy consolidations for approval, and executes safe batch edits via the live `lightroom` MCP server (`@mskalski/lightroom-mcp`).
- **`/restore-photos`** — Restores and colorizes archival B&W/color scans with exact aspect-ratio preservation (`<OrigStem>-NN.<ext>`), outpaints `4:3`/`1:1`/`9:16` stills to 4K `16:9` hero frames, renders 2.5D Living Parallax clips, auditions Warm Vintage conceptual story illustrations, and manages the native Lightroom Classic `AGVSRestore.lrplugin` via `agvs-restore` (active model configured centrally in `studio.conf -> models.image_restore`).
- **`/clone-graphic-style`** — Reverse-engineers broadcast graphic design tokens (colors, borders, accents, elevation palette) from any screenshot or YouTube timestamp into `03_Style_Presets/<name>.json` for 30fps ProRes 4444 animated `V2` overlays (`animated_climb_profile`, `animated_stat_gauge`, `animated_lower_third` in `agvs_core.motion_graphics`).
- **`/roadtrip`** — **Offline & Low-Connectivity Road-Trip Toolkit (`agvs_core.roadtrip_offline` & `export_cleanup`):** Checks backlog readiness, transcribes EN/RU/UA camera speech 100% offline on Apple M5 Metal GPU (`whisper-cli` + `ggml-large-v3-turbo.bin`), drafts `Storyboard.md` outlines or indexes contact-strip subclips offline via local `ollama` (`gemma3:12b`), pre-caches Esri GPX topo tiles, and cleans up verified YT+Flickr exports.

---

## 4. FilmCraft Live Bridge Launch Command

Before calling `filmcraft` MCP tools, ensure FilmCraft is running with its working directory set to `~/Movies/Cache_And_Previews` (so render caches never pollute Google Drive):

```bash
mkdir -p ~/Movies/Cache_And_Previews && cd ~/Movies/Cache_And_Previews
open -a FilmCraft --args --control 9876
```

---

## 5. Secret Management & 1Password Protocol (Alexander's Convention)

Whenever secrets (API keys, OAuth tokens) need to be stored or referenced, always follow Alexander's `direnv-manager` protocol:
- **Account:** `my.1password.com`
- **Vault:** `Private`
- **Category:** `API_CREDENTIAL`
- **Item Title:** `envvar:<VARIABLE_NAME>` (e.g. `envvar:FLICKR_API_KEY`, `envvar:GEMINI_API_KEY`, `envvar:GEMINI_VOICE_ID`)
- **Field:** `credential[concealed]=<secret_value>`
- `~/Gdrive-gmail/.envrc` automatically loads and exports all `envvar:*` items into the environment at shell startup.
- **Zero Redundant `direnv exec` / `op` Prompts Law:** Because Antigravity is launched from an authenticated terminal session that has already inherited `$GEMINI_API_KEY`, `$GEMINI_VOICE_ID`, `$FLICKR_API_KEY`, etc., **NEVER wrap shell commands in `direnv exec .`** (and never invoke `op read` if the envvar is already set in `os.environ`)—doing so triggers repeated 1Password biometric prompts! Always run `./.venv/bin/python ...` directly; only check `direnv` if an expected envvar is actually missing (`[ -z "$GEMINI_API_KEY" ]`).
- **Voice-Over Persona & Secret Security (`GEMINI_VOICE_ID`):** We use clean standard/prompted Google Gemini TTS voices (e.g. `Charon` / prompted baritone persona) rather than raw voice cloning (`type: "replicated"` produced inaudible output and wasted API quota). If a custom `voice_*` persona ID is used, never hardcode raw `voice_*` IDs or API keys into tracked Git files—keep credentials in 1Password (`envvar:*` in vault `Private`) and reference `$GEMINI_VOICE_ID` via `studio_config.get_gemini_voice_id()`.
