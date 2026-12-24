---
name: ingest-media
description: Universal pre-processor & synchronized ride-transcript generator for any video project folder (cycling ride, hike/excursion, party/event, or archival slideshow). Auto-fetches missing Strava 1Hz GPX, runs ranger-sync clock alignment, transcribes every spoken word across all cameras into chronological telemetry-tagged transcript.md (ready for AI Coach feedback & /storyboard), converts HEIC to JPG, extracts .proxies/ video thumbnails, and saves project_manifest.json to Google Drive 04_Project_Catalog/YEAR/.
---

# Ingest, Synchronize & Transcribe Universal Project Media (`/ingest-media`)

## Execution Instructions (`agvs_core.ingest_sync`)
1. Runs seamlessly on **Gemini 4 Carbon / Argon** (Google AI Ultra unified frontier workflow).
2. Execute the thin CLI wrapper `scripts/ingest_and_sync_media.py` (backed by `agvs_core.ingest_sync`) without reading its source code into context.
3. Run `ingest_and_sync_media.py` on the target folder (add `--transcript-only` when the user wants an immediate post-ride `transcript.md` for AI Coach feedback before building a video, `--force-resync` to re-run `ranger-sync`, or `--force-transcribe` to re-run Whisper):
   ```bash
   # Full Stage 0 Ingest (GPX auto-fetch + clock sync + synchronized transcript.md + proxies + manifest):
   ./.venv/bin/python ./.agents/skills/ingest-media/scripts/ingest_and_sync_media.py --project-dir "<path_to_folder>" --genre auto

   # Express Post-Ride Coach Transcript Mode (skips proxy JPEGs & cloud subclip vision; caches sync + transcripts for later full ingest/storyboard):
   ./.venv/bin/python ./.agents/skills/ingest-media/scripts/ingest_and_sync_media.py --project-dir "<path_to_folder>" --transcript-only
   ```
   *(What this does automatically:*
   - *Auto-fetches 1Hz Strava GPX streams (`lat`, `lon`, `ele`, `time`, `power`, `hr`, `cadence`) into `<path_to_folder>/<ride>.gpx` via `strava_intel.fetch_and_write_strava_gpx` whenever no `.gpx` file was manually exported.*
   - *Converts `.HEIC` $\rightarrow$ `.jpg` and copies all EXIF + GPS + macOS Finder `FileCreateDate`/`FileModifyDate` from `.HEIC` to `.jpg`.*
   - *Runs `ranger-sync apply --auto-shift --rename-shifted --write-filesystem` to auto-detect BleeqUP Camera SoC sleep-oscillator drift (both whole-ride drift and mid-ride Camera Settings sync overlaps), rename shifted BleeqUP 13-digit epoch filenames to their true capture time, inject GPX coordinates, and align macOS Finder creation/modification dates across all BleeqUP and iPhone files so Quick Look scrolls in 100% chronological shot order.*
   - *Extracts `.proxies/*_head.jpg` (`t=0.1s` first frame), `*_thumb.jpg` (`25%`), and `*_strip.jpg` (`3x2` sheet), and runs `verify_and_refine_bleequp_stop_sync` to catch and refine any subtle `10–300s` stop-arrival RTC drift.*
   - ***Built-In Synchronized Multi-Camera Speech Transcription (`transcript.md` + `.proxies/offline_transcripts.json`):** Right after all camera clocks are locked—and **before** any scene selection or subclip vision runs—extracts `16 kHz` audio in 8-way parallel and runs batched Apple Silicon Metal `whisper-cli` (`ggml-large-v3-turbo.bin`) across every video clip. Writes a unified, chronological, multi-camera-deduplicated **`transcript.md`** (with local wall-clock time, elapsed ride time, GPX milepost `mi`/`km`, speed `mph`, watts `W`, HR `bpm`, and grade `%` on every spoken comment, plus a per-clip timecode index) to **both** `<path_to_folder>/transcript.md` and `04_Project_Catalog/YEAR/<project>/transcript.md`!*
   - ***Mandatory Visual Landmark GPX Ground-Truth Anchor Check (`--gpx-anchor`):** Right at ingest time—before writing or polishing `Storyboard.md`—inspect `*_head.jpg` / `*_strip.jpg` on at least 2 distinct ride clips (early + late route) showing unmistakable roadside landmarks (speed-limit signs before bridges, roundabouts, town signs, iconic buildings) and cross-check/lock them against GPX coordinates via `--gpx-anchor "CLIP@SEC=LAT,LON:LABEL"` (adding `--apply-anchor-shift` if `|residual_clock_drift_s| > 5.0s`). This guarantees zero timeshift error propagates into `Storyboard.md` and locks `recommended_in_s` so `t=0.0s` landmarks are never trimmed off!)*
4. Read the resulting `project_manifest.json` summary block (`detected_genre`, `storyboard_status`, `transcript_file`, `recommended_music_candidates`, and `project_summary`) and report:
   - Path to the synchronized **`transcript.md`** (`04_Project_Catalog/YEAR/<project>/transcript.md`, ready to share directly with the AI Cycling Coach or review before storyboarding) and count of voiced clips / spoken utterances.
   - Detected Project Genre (`cycling_ride`, `hike_outdoor`, `social_event`, or `archival_slideshow`).
   - Status of `Storyboard.md` (`existing`, `created_skeleton_needs_refinement` — if skeleton, immediately transition into `/storyboard` visual inspection!).
   - Top recommended background music tracks from `03_Audio_Library/01_Curated_BGM/` (or suggest running `/find-music` on open YouTube Audio Library / CreatorMix tabs if the category folder is empty).
5. **Stage 0.5 Pre-Cockpit Lightroom Still Import (`agvs-hygiene import-stills --open-lr`):** Whenever camera stills (`.HEIC`/RAW, BleeqUP Rover `.JPG`s, or standalone `.JPG`s) exist in `<path_to_folder>`, immediately run `./.venv/bin/agvs-hygiene import-stills --project "<project_folder_name>" --open-lr` (**pass the bare `<project_folder_name>`, NEVER the full `/Users/...` directory path!**) so stills land in `~/Pictures/YEAR/<Event_or_Trip>` (`Collections ▸ AGVS ▸ Last Import — To Review`) for Alexander to trash bad/duplicate tries (`⌘⌥⇧⌫`) and apply Lightroom AI perfection **before** exporting surviving keepers via `lightroom` MCP `export_photos` into `<path_to_folder>/lr_curated/` for **Cockpit Part 1** and `/build-timeline` (`LR_Published_4K` Publish Service retired).
