---
name: swap-music
description: Swaps the background music track on audio lane A2 of the active FilmCraft or DaVinci Resolve timeline with another track from 03_Audio_Library/01_Curated_BGM/ or personal_music/ (local Mac iMusic library) and re-calibrates EBU R128 loudness, speech ducking, and fades.
---

# Instant Background Music Track Swapper (`/swap-music`)

## Execution Instructions (`agvs_core.services.swap_music`)
1. Run seamlessly on **Gemini 4 Carbon / Argon** (Google AI Ultra unified frontier workflow).
2. If Alexander asks to "try a different song" without naming a specific file, list unused candidate tracks from `03_Audio_Library/01_Curated_BGM/` via `agvs_core.music_catalog.recommend_music_tracks()`, search his local Mac iMusic library (`fetch_creatormix_catalog.py --personal --search / --artist`, stored portably as `personal_music/<Artist>/<Album>/<Track>`), or pull a fresh track from CreatorMix / YouTube Audio Library via `/find-music`.
3. Update `bgm_track` in `timeline_spec.json` (`agvs_core.services.swap_music`) and re-run `build_timeline.py --project-dir ...` (or `--mux-audio-only` for an instant `0.4s` audio-only re-mux when video cuts are unchanged—including swapping out any rare commercial track that hit a territory block during `Unlisted` YouTube upload check):
   - Automatically recalibrates `A2` via `agvs_core.audio_dsp.calculate_bgm_gains()` (`180 Hz` midrange RMS, Mandatory Peak Headroom Guard $\le -1.5\text{ dBFS}$, `-15.5..-18.0 dB` open swells, smooth `6.0–7.5 dB` keyframed speech ducking to `-21.5..-24.5 dB`, `+1.5 dB` mellow offset + `1.8 kHz` presence EQ) with `1.5s` intro fade-in and unified `2.2s` half-sine outro fade-out.
4. **Diegetic Rover Open-Ear Music Auto-Sync (`agvs_core.rover_music_sync`):** Whenever a BleeqUP Rover `VIDEO_*.MP4` clip captures music playing from Alexander's open-ear speakers, run `./.venv/bin/python -m agvs_core.rover_music_sync --project-dir 04_Project_Catalog/YEAR/<project> --apply` to identify the exact song (`shazamio`), resolve clean studio audio from `personal_music/...` or `matched_ride_music/...`, and phase-lock `bgm_in_s` (`~5–14 ms` sub-frame precision via macOS `ShazamKit`) onto Track `A2`.
