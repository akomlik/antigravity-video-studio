# 🚗 AGVS Tesla Road-Trip Quickstart (Palm Springs Edition)

Everything has been pre-staged on your Mac's NVMe SSD over 1G home fiber so you can cut, preview, and export 4K films from the passenger seat with spotty or zero cellular signal.

---

## 1. Two-Second Setup When Getting in the Car

1. **Plug iPhone into MacBook via USB-C** (instead of Wi-Fi Hotspot) and enable **Low Data Mode** on `iPhone USB` in macOS *System Settings -> Network*.
   - Keeps iPhone charged, avoids CarPlay/Tesla Wi-Fi conflicts, stops background Google Drive/iCloud sync from choking the pipe, and survives 75 mph cell-tower handoffs.
2. **Keep Antigravity Open** (sleep the MacBook lid rather than quitting, so `$GEMINI_API_KEY` and `$GEMINI_VOICE_ID` stay warm in memory with zero 1Password cloud prompts).
3. **Launch FilmCraft Bridge Locally (0 Internet Needed):**
   ```bash
   mkdir -p ~/Movies/Cache_And_Previews && cd ~/Movies/Cache_And_Previews
   open -a FilmCraft --args --control 9876
   ```

---

## 2. Your Pre-Staged Backlog (`~/Movies/2026/` & `04_Project_Catalog/2026/`)

All **6 un-ingested folders** have already been `ranger-sync` aligned, `.HEIC -> .jpg` converted, `.proxies/` contact-sheet indexed (`_subclips.json`), GPX flashback-scanned (`.flashback_candidates/`), Esri topo-tile cached (`2,642` tiles), and **100% pre-transcribed (`EN`/`RU`/`UA`/`ES`) via local Metal Whisper**:

1. **`2026-11-09_PCH_Trivia`** (`cycling_ride` — 14.4 mi / 23.2 km, Mark 1973 interview at Pro Cycle Hire)
2. **`2026-11-21_Encarnacio_Dinner`** (`social_event` — Spanish/Russian dinner & ensaimada conversation)
3. **`2026-11-22_Alcudia_X3_Push-B`** (`social_event` / X3 Force Push Day + Forn Can Torres almond cake & chess)
4. **`2026-11-24_Last_Ride`** (`cycling_ride` — 15.1 mi / 24.3 km final Mallorca loop)
5. **`2026-11-25_Flight_Home`** (`social_event` — Mallorca -> California journey home)
6. **`2026-11-28_Mt.Eden_Loop`** (`cycling_ride` — 22.0 mi / 35.5 km first ride back home + Xert PR!)

*(Plus already-rendered exports waiting for Wi-Fi upload: **`2026-11-16_Crocodile_Swim`** [YT + Flickr] and **`2026-11-12 BleeqUP_Battery_Test`** [Flickr]).*

---

## 3. How to Work Across Signal Conditions

### 📶 When You Have Even 1 Bar of LTE (or at a Supercharger Stop)
Work normally right here in Antigravity chat (uses only ~50–300 KB per message because all proxies, subclips, and transcripts are already cached locally!):
- `/storyboard 2026-11-28_Mt.Eden_Loop` — Co-design `Storyboard.md` & polish trilingual scripts.
- `/build-timeline 2026-11-28_Mt.Eden_Loop` — Synthesize Gemini TTS voice-over (tiny ~1 MB download), build `.fcproj`, scrub/approve in **FilmCraft**, and render 4K `.mp4` + `_RU.mp4` locally on M5 GPU.

### 📵 When You Hit 0-Bar Highway Dead Zones
1. **Scrub & Render in FilmCraft:** Review timelines, swap music (`/swap-music` — **64 curated BGM tracks** cached locally), and export 4K `.mp4` + `_RU.mp4` (`--render-export`).
2. **Offline Local AI Commands (`whisper-cli` Metal + `ollama` `gemma3:12b` Vision):**
   ```bash
   # Check backlog status & offline readiness
   ./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py status

   # Draft a Storyboard outline 100% offline with local Gemma 3 12B
   ./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py draft-storyboard \
     "$HOME/Movies/2026/2026-11-24_Last_Ride" --notes "Final Mallorca spin before flying home"

   # If you shoot new clips in Palm Springs & ingest with 0 signal:
   AGVS_OFFLINE=1 ./.venv/bin/python ./.agents/skills/ingest-media/scripts/ingest_and_sync_media.py \
     --project-dir "$HOME/Movies/2026/<new_folder>" --genre auto
   ./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py transcribe "$HOME/Movies/2026/<new_folder>"
   ```

### 🌴 Once on Palm Springs Wi-Fi
Batch-upload your finished exports (`/publish-youtube` + `/publish-flickr`). Under **Article XVI (Post-Publish Export Cleanup Law)**, as soon as **both** YouTube and Flickr confirm live URLs, AGVS will **automatically delete** the multi-GB `.mp4` files from `~/Movies/Exports/2026/` while keeping `.fcproj`, `Storyboard.md`, `.srt`, and thumbnails safe in `04_Project_Catalog/2026/`.
