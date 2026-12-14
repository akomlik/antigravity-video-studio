---
name: find-music
description: Curates, filters, previews, and auto-saves matching background music primarily from Epidemic Sound MCP (agvs_core.epidemic_sound, including acoustic matching to any playlist song heard on Rover/DJI chin-mic + 4-stem downloads), plus CreatorMix, YouTube Audio Library, local 03_Audio_Library/01_Curated_BGM/, or Alexander's local Mac iMusic collection (personal_music/...).
---

# Epidemic Sound MCP & Multi-Source Music Matcher (`/find-music`)

## Purpose
Implements the **"Epidemic Sound Primary Score + Live `A1` Speaker Cameo Workflow"** and the **Anti-Monotony & Mandatory Music Non-Reuse Law**:
1. **Zero Music Reuse Across Projects:** Every video must have a unique soundscape. Tracks used in past projects (`04_Project_Catalog/*/timeline_spec.json`, `Storyboard.md`, and `.fcproj`) are automatically excluded.
2. **Epidemic Sound MCP (`agvs_core.epidemic_sound`) as Primary Broadcast Catalog:** Uses Alexander's safelisted `@akomlik` **Epidemic Sound Creator** subscription (`envvar:EPIDEMIC_SOUND_MCP_API_KEY` in 1Password `Private` vault, exposed both via Antigravity `epidemic-sound` MCP and `python -m agvs_core.epidemic_sound`) to search 55,000+ broadcast-grade tracks (defaulting to instrumental so vocals never clash with VO or live speech!), acoustically match any playlist song detected on Rover/DJI chin-mic (`--similar "<Artist> <Song>"`), and download studio masters + stems into `03_Audio_Library/01_Curated_BGM/<Category>/[BPM]bpm_[Mood]_[TrackName]_ES_[Artist].mp3`!
3. **Scene-Matched Hybrid Scoring Law (Zero Tinny `A1` Speaker Snippets!):** Never insert short tinny raw open-ear `A1` speaker-bleed clips—always keep `A2` studio-clean and matched to the **visual energy on screen**:
   - **Dramatic Action / Hard Climbs & Fast Descents:** Clean Hi-Fi studio tracks from Alexander's on-ride playlist / `personal_music/` (when never used in a prior project and NOT on the **YouTube Global-Block Blacklist**: **AC/DC** [proven global block on *"Dogs of War"*], **Led Zeppelin**, **Eagles / Don Henley**, **The Beatles**, **Pink Floyd**, **Metallica**, **Prince**—for blacklisted artists, automatically substitute an acoustically matched **Epidemic Sound** rock track via `--similar "<Song> <Artist>"`!) or punchy Epidemic Sound tracks.
   - **Stopped Scenic Vistas, Nature Overlooks & Leisurely Flat Recovery Cruising:** Warm, **melodic Epidemic Sound instrumentals** (`02_Scenic_Wonder` fingerstyle/ambient guitar for stopped overlooks; `01_Rolling_Cadence` laid-back `95–112 BPM` melodic acoustic/folk groove for easy cruising) so calm scenes never get steamrolled by hard rock!

## Directory & Taxonomy Standard
All saved tracks live inside `03_Audio_Library/01_Curated_BGM/`:
- `01_Rolling_Cadence/` — `110–125 BPM`: steady pedaling, flat roads, coastal lanes
- `02_Scenic_Wonder/` — `80–105 BPM` Ambient / Melodic: wide panoramas, summits, rainbows, coastal hikes
- `03_Punchy_Climbs/` — `120–140 BPM` Upbeat / Driving: out-of-the-saddle efforts, fast descents
- `04_Warm_Social_And_Retro/` — `75–115 BPM` Acoustic / Bossa / Café / Retro: market trips (`SaPobla_Market_Trip`), café stops, parties, and 1975+ / 1980–1984 archival slideshows
- `05_Short_Transitions/` — `15–30s` stingers, comedic riffs, quick intros

**Filename Format:** `[BPM]_[Mood]_[TrackName]_[Artist].mp3`  
*(Examples: `118bpm_ChillBeat_CircuitRush_TheMiniVandals.mp3`, `085bpm_WarmChillhop_BubbleGum_Creatormix.mp3`)*

## Step-by-Step Execution Workflow

### Step 1: Analyze Project / Clip Motion Profile, Diegetic Audio Across ALL Cameras & Duration
1. Read `<project_dir>/Storyboard.md` and `<project_dir>/project_manifest.json` (or inspect the target video clip).
2. **Mandatory All-Camera Diegetic Music Scan (`agvs_core.rover_music_sync`):** Scan audio across **ALL** camera video sources—`BleeqUP Rover` (`VIDEO_*.MP4`), `DJI Osmo Action 5 Pro` (`DJI_*.MP4` Stream `#0:1` wireless chin Mic Mini, which captures Rover's open-ear speakers even when Rover isn't recording; never scan wind-clipped `DJI_*_D.WAV`), AND `iPhone` (`IMG_*.MOV`, `A001_*.MOV` party, bar, restaurant, or street music scenes)—to surface any songs actually playing during the scene and sub-frame sync them via Apple `ShazamKit`.
3. Determine target video duration and scene phases (e.g. `01_Rolling_Cadence` $\rightarrow$ `04_Warm_Social_And_Retro`).
4. Scan past projects in `04_Project_Catalog/` to compile the list of excluded (already used) tracks.

### Step 2: Source Fresh Music (Epidemic Sound MCP Primary, CreatorMix / YouTube / Personal Fallback)

#### Option A (Recommended Primary): Epidemic Sound MCP Search, Acoustic External-Song Match & Auto-Download (`agvs_core.epidemic_sound`)
```bash
# 1. Find fresh instrumental Epidemic Sound tracks acoustically similar to the song playing on Rover/chin-mic:
./.venv/bin/python -m agvs_core.epidemic_sound --similar "Dogs of War AC/DC" --dur-min 115 --dur-max 280

# 2. Or search by vibe, BPM, genre, mood, and instruments (automatically excludes previously used tracks):
./.venv/bin/python -m agvs_core.epidemic_sound --search "driving desert hard rock guitar" --bpm-min 118 --bpm-max 136

# 3. Download the winning track (and optional isolated DRUMS/BASS/INSTRUMENTS stems) directly into 01_Curated_BGM:
./.venv/bin/python -m agvs_core.epidemic_sound --download "<RECORDING_UUID>" --category "03_Punchy_Climbs" --stems
```

#### Option A2: Direct CreatorMix Online Search & Auto-Download (Zero-Cost Fallback)
Run `fetch_creatormix_catalog.py` with your desired genre or search terms:
```bash
# Search fresh, never-used tracks in a specific genre:
python3 ./.agents/skills/find-music/scripts/fetch_creatormix_catalog.py --genre chillhop --max-duration 180

# Download the winning track (e.g. candidate #2):
python3 ./.agents/skills/find-music/scripts/fetch_creatormix_catalog.py --genre chillhop --download-idx 2
```
*The script downloads the high-quality MP3 directly from CreatorMix CDN, formats it with the standard `[BPM]_[Mood]_[TrackName]_Creatormix.mp3` naming convention, moves it into `03_Audio_Library/01_Curated_BGM/<Category>/`, and updates `music_catalog.json` automatically!*

#### Option B: YouTube Studio Audio Library Browser Tab (`studio.youtube.com`)
If searching for specific ambient or vintage moods in the YouTube Audio Library:
1. Connect via `chrome-devtools` or `/browser` to your open YouTube Studio tab.
2. Apply filters: Duration `< 3:00`, Genre (`Dance & Electronic`, `Ambient`, `Folk & Acoustic`), Mood (`Inspirational`, `Happy`, `Calm`).
3. Download the track to `~/Downloads` and run `save_music_track.py` to auto-tag and move it:
   ```bash
   python3 ./.agents/skills/find-music/scripts/save_music_track.py \
     --source latest \
     --bpm 118 \
     --mood "ChillBeat" \
     --title "Circuit Rush" \
     --artist "The Mini Vandals" \
     --category "01_Rolling_Cadence" \
     --source-site "YouTube_Audio_Library"
   ```

#### Option C: Alexander's Personal Local Mac iMusic / iTunes Collection (`personal_music/...`)
Alexander's local `~/Music/iTunes/iTunes Media/Music` folder contains **2,736 DRM-free `.mp3`/`.m4a` tracks across 97 artists** (configured as `personal_music_dir` in `studio.conf`). For `@akomlik`'s non-monetized channel, commercial favorites are explicitly allowed under Article V (verified via `Unlisted` first upload, swappable in `0.4s` via `/swap-music` if a rare holdout blocks worldwide):
```bash
# Search by artist or song/album keyword (excludes previously used project tracks automatically):
./.venv/bin/python ./.agents/skills/find-music/scripts/fetch_creatormix_catalog.py --personal --artist "Chris Norman" --limit 10
./.venv/bin/python ./.agents/skills/find-music/scripts/fetch_creatormix_catalog.py --personal --search "moonlight" --limit 10
```
*Zero-Copy & Zero-Absolute-Path Standard:* Never copy personal `.mp3`/`.m4a` files into Google Drive and never write `/Users/...` into `timeline_spec.json` or `Storyboard.md`. Store the returned portable virtual path directly (e.g., `"personal_music/Chris Norman/Interchange/07 Mistral Moonlight.mp3"`), which `agvs_core.config.resolve_bgm_track_path()` resolves dynamically at build/preview/render time!

### Step 3: Confirm to Creator & Offer Timeline Placement
Report the new track to Alexander and offer to place it on Track `A2` via `/swap-music` or `/build-timeline`.

---

## 4. Musical Arrangement & Mobile Translation Best Practices
When selecting or recommending tracks, always consider speaker physics and mobile playback:
- **Midrange-Rich Arrangements (Preferred for Action & Cycling):** Tracks with acoustic guitars, brass, rhythm piano, crisp snares, or bright synth leads (**500 Hz – 4 kHz**) cut effortlessly through wind noise and phone speakers. They sound louder and punchier without needing fader boosts.
- **Sub-Bass Heavy Tracks (Chillhop / Lo-Fi):** Tracks centered on heavy 60–100 Hz 808 kicks sound great on subwoofers but quiet on phones. AGVS automatically applies a **1.8 kHz Presence EQ** and enforces the **Mandatory Peak Headroom Guard (ceiling $\le -1.5\text{ dBFS}$)** to prevent bass clipping, but tracks with natural acoustic midrange clarity will always translate better across devices.
