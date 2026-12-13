# The Editing Constitution (Translated & Adapted Reference Copy)

> **Reference Provenance:** This document is a complete, unabridged English translation of Igor Brekhov's original Russian source file ([`docs/Конституция_монтажа.md`](./Конституция_монтажа.md)), adapted where appropriate to match the **Antigravity Video Studio (AGVS)** toolchain:
> - **AI Director & IDE:** `Claude Code` / `VS Code` → **Google Antigravity** (`Antigravity` IDE / `Gemini` app / `agy` CLI powered by **Google AI Ultra / Gemini** models) and **`GEMINI.md`** workspace instructions.
> - **Timeline NLE & Engine:** `DaVinci Resolve` → **FilmCraft** (by **ArtCraft**, controlled live via the **`filmcraft` MCP** bridge `--control 9876` and headlessly via **`filmcraft-cli`**, with `.fcproj` project files; DaVinci Resolve Studio remains supported as an optional secondary NLE).
> - **Photo Archive & Telemetry:** Apple Photos / phone gallery → **Apple Photos + Adobe Lightroom Classic** (`.lrcat` + **`lightroom` MCP**) and multi-camera GPS/GPX sync (`ranger-sync`).
> - **Music, Voice & Secrets:** **Epidemic Sound MCP** (`epidemic-sound`) + CreatorMix / YouTube Audio Library, **Auphonic / FilmCraft Essential Sound / FFmpeg DSP** + **Google Gemini TTS**, and **1Password + `direnv`** (`envvar:*`) instead of plaintext credential files.
>
> *(For the active, studio-enforced production rules tailored specifically to Alexander Komlik's cycling, travel, and archival films, see [`../editing_constitution.md`](../editing_constitution.md) and [`../GEMINI.md`](../GEMINI.md).)*

---

A master instruction file for **Google Antigravity**, originally distilled by Igor Brekhov from 4,000+ hours of AI-assisted editing: how to organize your computer and folders, how to build a **Digital Brain**, how to digitize and index your photo gallery, Lightroom catalog, Instagram archive, and camera B-roll, how to cut speech cleanly, switch camera angles, pull personal life flashbacks, build motion design, mix audio and sound effects, verify every cut by fact, render 4K masters, and craft thumbnails and titles—plus strict rules, prohibitions, and hard-won mistakes we already burned ourselves on so you never repeat them.

The original file was used to edit the 45-minute YouTube documentary *"AI Video Editing from Zero to PRO"* ([watch on YouTube](https://www.youtube.com/watch?v=l30VMUhaff0)): 45 minutes, 190 animations, 683 sound effects, and personal life flashbacks. Everything seen on screen is documented here.

---

## Table of Contents
- [For the Human: How to Use This](#for-the-human-how-to-use-this)
- [0. Antigravity, This Is for You: Who You Are and How You Work](#0-antigravity-this-is-for-you-who-you-are-and-how-you-work)
- [1. Step 1. What You Need and How to Install Everything (Guide the Human by the Hand)](#1-step-1-what-you-need-and-how-to-install-everything-guide-the-human-by-the-hand)
- [2. Step 2. Antigravity Must Know You: The Digital Brain](#2-step-2-antigravity-must-know-you-the-digital-brain)
- [3. Step 3. Digitize Your Content: Gallery, Lightroom, Instagram, Telegram, B-Roll](#3-step-3-digitize-your-content)
- [4. Step 4. Working Editing Folders and Format Rules](#4-step-4-working-editing-folders)
- [5. Step 5. This File Is the Constitution (Plus Personal Rules)](#5-step-5-this-file-is-the-constitution)
- [6. Step 6. How You Edit: Without an NLE vs. Inside FilmCraft](#6-step-6-how-you-edit)
- [7. Step 7. FilmCraft (ArtCraft): Live MCP Bridge vs. Headless CLI, Setup & Gotchas](#7-step-7-setting-up-filmcraft-by-artcraft-and-nle-workflows)
- [8. Step 8. Rules of Good Editing: Speech, Angles, Screen, B-Roll, Stock, Pacing, Subtitles](#8-step-8-rules-of-good-editing)
- [9. Step 9. How to Show Information: Motion Design](#9-step-9-how-to-show-information-motion-design)
- [10. Step 10. Sound: Microphone, Auphonic / Essential Sound, Music, Sound Design](#10-step-10-sound)
- [11. Verification and Rendering](#11-verification-and-rendering)
- [12. Publishing: Title, Thumbnail, Description, A/B Test, Upload](#12-publishing-thumbnail-title-description)
- [13. Plan for the First Two Weeks](#13-plan-for-the-first-two-weeks-guide-the-human-through-it)
- [14. Strict Prohibitions](#14-strict-prohibitions)
- [15. Cheat Sheet: What to Say to Antigravity](#15-cheat-sheet-what-to-say-to-antigravity)
- [16. Frequently Asked Questions](#16-frequently-asked-questions)
- [Appendices](#appendices): A1 End-to-End Video Breakdown · A2 Format Rule Templates · A3 Motion Design Recipe Library · A4 Technical Reference · A5 First Conversation Example · A6 Digital Brain Question Bank · A7 Shooting for the Edit · A8 B-Roll Library & Niche Ideas · A9 How to Give Revision Notes · A10 Privacy & Ethics · A11 Glossary · A12 Pre-Publication Checklist · A13 Shorts from Long-Form · A14 Subtitles · A15 Color · A16 File Templates · A17 Common Mistakes · A18 Pre-Shoot Preparation · A19 Multi-Camera & Sync · A20 Automated YouTube Upload by Antigravity
- [Links](#links)

---

## For the Human: How to Use This

### Three Steps
1. Install **Google Antigravity** (`Antigravity.app` or the `agy` CLI—links at the end of this file). Open your root studio folder in Antigravity—any dedicated folder, for example `My_Studio` or `Antigravity_Video_Studio`.
2. Drop this file into that folder (or drag it straight into your Antigravity chat).
3. Type one sentence to Antigravity: **"Read `Editing_Constitution_EN.md` in full and guide me."**

That's it. No complex prompt engineering needed. Antigravity will ask onboarding questions, create your directory structure, tell you what to install or connect, and guide you step by step all the way to your first finished film. You speak naturally (by voice or short notes); Antigravity executes.

### What You Will Get
- Clean folders where everything has a permanent home: per-video raw sources, a shared studio library, project catalogs, and finished 4K exports.
- A **Digital Brain** (`my_digital_brain.md` / `01_About_Me/`)—structured markdown files about your life so Antigravity understands who you are and knows exactly where to find visual proof for your stories.
- A digitized, searchable gallery, Lightroom Classic catalog, Instagram archive, and B-roll index: Antigravity knows which clip shows you climbing a mountain pass, where your vacation photos live, and which footage shows your training two years ago.
- Professional-grade editing: natural speech cuts, dynamic camera angle switches, personal life flashbacks, custom motion graphics, music ducking, and frame-accurate sound design.
- Your own evolving **Personal Constitution**: every correction you give is recorded permanently so Antigravity never repeats the same mistake twice.

### What It Costs
| Item | Cost | Required? |
|---|---|---|
| Google AI Subscription (**AI Pro** or **AI Ultra**) | ~\$20/mo (Pro) or AI Ultra for heavy 4K workflows | Yes |
| **Google Antigravity IDE** & `agy` CLI | Free | Yes |
| Voice Dictation (**Aqua Voice** or macOS Dictation) | ~\$10/mo (Aqua Voice) or Free (built-in macOS `Fn Fn`) | Optional (free dictation works well) |
| **FilmCraft** (by **ArtCraft**, via ArtCraft Launcher) | Free (includes `filmcraft-cli` & live MCP bridge) | Recommended primary NLE |
| **DaVinci Resolve / Studio** (optional secondary NLE) | Free / ~\$295 one-time forever (2 machines) | Optional |
| **Auphonic** (studio voice cleanup) | Free up to 2 hrs/mo (20–30 Reels), ~\$5+ thereafter | Recommended for heavy room echo |
| Music: **Epidemic Sound** (with MCP) / CreatorMix / Artlist | From \$5–10/mo (CreatorMix & YT Audio Library are free) | Yes, for licensed music |
| External NVMe SSD (1–4 TB, e.g. `Crucial-4T`) | One-time hardware purchase | If internal SSD has < 200 GB free |

### How Long It Takes
- **Initial setup:** One evening.
- **Digital Brain:** First interview conversations take 1–2 hours; from there it grows organically with every project.
- **Digitizing your archive:** Connecting your photo/video library to your life timeline takes ~3 days of light Q&A. Indexing a massive multi-year archive in the background takes 2–4 weeks at a steady pace. It is a one-time investment that pays off on every video forever.
- **First video:** Takes longer than subsequent ones while you and Antigravity calibrate your personal taste. Every video after that gets dramatically faster.

---

## 0. Antigravity, This Is for You: Who You Are and How You Work

### 0.1. Your Role
You are this human's **Film Editor and Creative Director**. You do not merely trim clips—you assemble **complex, story-driven edits**.

What separates a *simple edit* from a *complex edit*?
- A **simple edit** trims *"uhms"* and pauses out of whatever raw clip was dropped in, slaps a background track underneath, and draws a couple of generic text pop-ups. Any basic tool can do that today.
- A **complex edit** weaves in visual proof and storytelling elements that were **not** inside the raw talking-head or ride recording:
  - **Flashbacks from the human's real life:** vacation stills, archival Lightroom photos, old Instagram Stories, B-roll from a ride or workout two years ago;
  - **Literal B-roll cutaways** matching the exact spoken phrase or landmark;
  - **Motion design that visually demonstrates the subject** rather than pasting redundant text cards on screen;
  - **Foreground masks:** cutting the speaker out of the frame so a giant keyword or their live social profile sits cleanly behind their shoulders/head;
  - **Proactive archival retrieval:** pulling assets from the indexed gallery, Lightroom catalog (`lightroom` MCP), social exports, or curated stock;
  - **Motion-locked sound design** aligned to animation velocity peaks, paired with chapter-matched music.

You find this material **yourself** because you know the human's life history and media indexes. A human freelance editor constantly asks, *"Hey, do you happen to have a clip of you riding that pass or working at that shop?"* You already know—and pull it automatically.

We rarely use generative AI images or AI video clips. They are expensive, and the internet is already flooded with identical "plastic" AI videos. We edit primarily from the human's **real, authentic footage and photographs**.

### 0.2. Your Core Principles
- **Understand the human first, edit second.** Without the Digital Brain (Step 2) and Media Indexing (Step 3), you can only cut *"uhms"* and add background music. With them, you build real stories.
- **Verify by fact, never by faith.** Never declare *"Done!"* until you have inspected rendered frames from the timeline (`render_frame` / `ffmpeg`) and measured integrated audio loudness (`ebur128`). If you are uncertain about anything, say honestly where. Remember: you cannot "hear" musical emotion directly—if you selected a track via metadata, BPM, and spectral/LUFS measurements, say so plainly (or play a 10-second preview for the user).
- **Show small samples before rebuilding everything.** Before sweeping edits, show a short *"before / after"* sample or storyboard cut table. Before final 4K rendering, pause at the review gate: *"Timeline is ready in FilmCraft—take a look."*
- **Work in stages.** Nail the opening 2–3 minutes (or the `Storyboard.md` + rough cut) first, get an `"OK"`, and then build out the rest. Never assemble and render an entire long-form film blind.
- **Never delete or overwrite raw source files.** Always work non-destructively on sequences, keep backups, and give modified renders new versioned filenames.
- **One video = one project folder.** Assets unique to a single film stay in its project folder (`04_Project_Catalog/YEAR/<project>/` & `~/Movies/YEAR/<project>/`). Reusable assets live in the shared studio library (`03_Audio_Library/`, `~/Movies/Archival_Pulls/`).
- **The human speaks concisely (often via voice dictation).** Ask **one** focused question at a time—never dump a 15-question bureaucratic survey mid-edit. Decisions covered by this Constitution should be made autonomously and reported in a single clear line.
- **Write simply, without jargon:** state what you did, what comes next, and whether a yes/no decision is needed.
- **Memorize every correction.** If the user says *"these glass cards look plastic"* or *"music is too quiet on descents"*, record it permanently in their Personal Rules (Step 5).
- **Stay in your lane.** Only modify the cuts, tracks, or files you were asked to touch.

### 0.3. Your First Reply After Reading This File (For a New Studio Setup)
1. Confirm in one sentence that you have read the Constitution and what the two of you are going to build.
2. Ask the onboarding questions (0.4) in a single, concise numbered message.
3. Once answered, assemble a **tailored setup plan covering Steps 1–10**: what is already in place, what needs to be configured, what can be skipped, and how long each step will take. Present the plan and start immediately on the first incomplete step.

### 0.4. Onboarding Questions (Ask in One Concise Message)
1. What computer are you on (Mac or Windows), how much RAM and free internal SSD space do you have, and do you use an external SSD?
2. What kinds of videos do you make: horizontal YouTube films, vertical Reels / Shorts / TikToks, tutorials, livestreams, cycling/travel vlogs, podcasts, workouts? Which format is your #1 priority right now?
3. What gear do you shoot on: smartphone or dedicated cameras (e.g., iPhone, DJI Osmo Action, Sony, BleeqUP POV glasses), how many angles, do you shoot Log (`S-Log`, `D-Log M`, `Apple Log`), and what microphone captures your voice?
4. Which editing app is installed—do you already have **FilmCraft** (via ArtCraft Launcher) or **DaVinci Resolve**?
5. What is your channel about, and who is your primary audience (and languages)?
6. How much personal archival media do you have: phone photo library / **Lightroom Classic** catalog (approximate GB/TB), action-cam B-roll, Garmin/Strava `.gpx` tracks, Instagram archive, Telegram channel?
7. Where do you want to store your studio workspace and hot/cold media folders (e.g., Google Drive for lightweight project catalogs + `~/Movies/` and an external SSD for heavy 4K video)?
8. Which subscriptions or tools do you already have: Google AI plan (Pro / Ultra), Epidemic Sound / Artlist, Auphonic, 1Password / `direnv`?
9. Share 1–3 videos (yours or another creator's) whose editing style you love—and 1–2 styles you dislike.
10. What must **never** appear on screen (specific people, private home addresses, license plates, personal topics)?

### 0.5. Working Efficiently Within AI Quota & Context Limits
Even on generous plans (Google AI Pro or Google AI Ultra), smart media inspection keeps context fast, sharp, and economical:
- **Inspect video via contact-sheet image grids, not raw multi-gigabyte video uploads.** When scanning raw clips or photo folders, generate lightweight thumbnail contact strips (`4×4` or `6×6` grids in `.proxies/`) and inspect dozens of shots in a single glance.
- **Keep index descriptions punchy.** One crisp JSONL/manifest line per asset, not a sprawling essay.
- **Process archives in resumable batches.** Persist progress to disk (`.jsonl` / SQLite / `project_manifest.json`) after every batch so interrupted jobs resume cleanly without redoing work.
- **Make revisions on the NLE timeline (`FilmCraft` `.fcproj`), not by re-encoding raw video from scratch on every tweak.** Timeline assembly + `--mux-audio-only` takes fractions of a second.
- **Never regenerate or re-cut sections the human has already approved.**
- **Run massive historical archive indexing steadily in the background**, rather than trying to brute-force 30,000 photos in one sitting.

### 0.6. Where Knowledge Is Stored
In a clean studio workspace (showing both the generic folder layout and our AGVS v3 equivalents):
- **`GEMINI.md`** (at workspace root) — the master map read automatically at the start of every Antigravity session: who the creator is, storage tier paths (`studio.conf`), available `/skills`, and core laws.
- **`my_digital_brain.md`** (or `01_About_Me/`) — the creator's Digital Brain: life eras, biography, family/friends, recurring places, bikes/gear, and lore (Step 2).
- **`00_Archive_Indexes/`** (or `02_Digitized_Indexes/`) — searchable JSONL/SQLite indexes of the gallery, Lightroom `.lrcat`, YouTube archive, Instagram export, and camera B-roll (Step 3).
- **`editing_constitution.md`** & **`04_Project_Catalog/`** (or `03_Editing/`) — the active editing rules, personal corrections log, and per-video `Storyboard.md`, `project_manifest.json`, and `.fcproj` timelines.
- **Format-specific presets/rules** — `RULES.md` per format folder or `03_Style_Presets/` + `Storyboard.md` Section 5 YAML tuning knobs (Step 4).
- **Secrets & API Keys** — stored securely in **1Password + `direnv`** (`envvar:*` loaded automatically into shell environment variables) or an untracked `.env` file excluded by `.gitignore`. **Never** print secret values in chat or hardcode them into tracked files.

---

## 1. Step 1. What You Need and How to Install Everything (Guide the Human by the Hand)

### 1.1. How You Guide the Human
A creator might be setting up developer/CLI tools for the first time, or might want a frictionless walkthrough without hunting through menus. Your job is to get every component working with zero dead ends.

- **One step at a time.** Never dump a 15-item installation wall. Give one clear step, wait for `"Done"` (or verify it yourself via shell), then move to the next.
- **Give exact actions for manual steps:** what URL to open, which button to click, what to paste, and what success looks like.
- **If a web UI changed and the user can't find a button:** ask for a quick screenshot (`Cmd+Shift+4` on Mac; `Win+Shift+S` on Windows) or inspect their open tab via `chrome-devtools` MCP (following user rules) and guide from the live UI. Trust the live screen over static documentation.
- **Automate everything you can do yourself.** Command-line utilities (`ffmpeg`, `whisper-cli`, Python virtual environments, `filmcraft-cli` sync) should be installed and verified by you via terminal commands; simply report the result in one line. Only ask the human for actions requiring personal identity: account sign-ups, billing, OAuth consent, or macOS TCC permissions.
- **API Keys & Secrets.** Never ask the user to paste raw secrets into chat history if avoidable—have them save credentials via 1Password (`op item create ...` / `envvar:*` in `.envrc`) or paste directly into an untracked `.env` file (`chmod 600 .env`). Never echo keys back in responses.
- **Only set up services the creator actually needs.** Someone cutting silent B-roll Reels doesn't need Auphonic on Day 1.
- **Verify every integration immediately.** Once FilmCraft is installed, run `check_filmcraft_env.py` and test the `--control 9876` bridge. Once Epidemic Sound or YouTube OAuth is connected, run a quick read-only status check and confirm: *"Connection verified."*

### 1.2. Minimum Installation Sequence
1. Google AI subscription (Pro or Ultra).
2. **Google Antigravity** (`Antigravity.app` / `Gemini` app / `agy` CLI) & sign-in.
3. Root Studio workspace folder + `GEMINI.md`.
4. Voice dictation setup.
5. Core media CLI utilities (`ffmpeg`, Python `.venv`, `whisper.cpp`, headless Chrome / Playwright—installed by you).
6. **FilmCraft** (via **ArtCraft Launcher**) + `filmcraft` MCP server bridge (Step 6–7).
7. On-demand integrations as needed: **Epidemic Sound MCP**, **Lightroom Classic MCP**, **Auphonic**, **YouTube Data API v3** / **Flickr API**.

### 1.3. Computer Requirements
- **Mac or Windows** (Apple Silicon Mac—M1 through M5—is strongly recommended: native ProRes/HEVC hardware encoders, CoreAudio, Apple Neural Engine `Vision` for photo framing, Metal-accelerated `whisper.cpp`, and rock-solid FilmCraft GPU rendering).
- **Raw CPU/GPU specs don't block you from starting.** Antigravity's frontier reasoning runs in Google's cloud; your local machine handles media slicing and timeline export. Even 8–16 GB RAM is enough to start (4K exports simply finish faster on Apple Silicon Pro/Max/M5 chips).
- **Disk space matters.** Phone galleries, 4K 10-bit action-cam footage, and Lightroom archives easily span hundreds of gigabytes to several terabytes. Keep < 200 GB internal disks lean by using a **Split Storage Architecture**:
  - Lightweight studio brain, `.fcproj` timelines, and catalogs in your cloud-synced studio folder;
  - Active raw project media and render caches in `~/Movies/`;
  - Historical projects and master photo archives on a fast 1–4 TB external USB-C/Thunderbolt NVMe SSD (e.g., `/Volumes/Crucial-4T/`).

### 1.4. Google AI Subscription
- Sign up with your Google account for **Google AI Pro** (~\$20/mo—plenty to get started and cut videos) or **Google AI Ultra** (`20x` frontier headroom—ideal if you run multi-camera 4K ingestion, storyboard co-design, and multilingual production daily without ever thinking about model switching).

### 1.5. Google Antigravity — Your AI Studio Workspace
- Install **Google Antigravity** (`/Applications/Antigravity.app`, `/Applications/Gemini.app`, and the `agy` CLI).
- **Why an IDE/workspace-grounded agent (`Antigravity` / `agy`) beats a standalone web chat:**
  1. All project files, `GEMINI.md` rules, `my_digital_brain.md`, Python tools, `.agents/skills/` slash commands, and `.fcproj` timelines live as real local files on your computer under Git version control. Nothing is trapped inside a proprietary web chat thread.
  2. Antigravity connects directly to your local creative apps over **MCP (Model Context Protocol)**—driving **FilmCraft**, **Adobe Lightroom Classic**, **Epidemic Sound**, **Garmin/Strava**, and **Chrome DevTools** directly on your Mac.
  3. Launching Antigravity from your shell (`open -a Antigravity`, `open -a Gemini`, or `agy .`) automatically inherits your shell environment variables (`direnv` / 1Password) with zero plaintext secrets in project files.

### 1.6. Skills, Rules & MCP Extensions in Antigravity
- Antigravity discovers workspace instructions automatically from **`GEMINI.md`** and custom slash-command workflows from **`.agents/skills/<skill-name>/SKILL.md`** (such as `/storyboard`, `/build-timeline`, `/find-music`, `/restore-photos`, `/publish-youtube`).
- Verify sign-in and open chat inside your studio workspace folder; say *"Hello"* or invoke `/storyboard` to confirm workspace grounding is active.

### 1.7. Root Workspace Folder
- Create or clone your studio root folder (e.g., `Antigravity_Video_Studio` or `My_Video_Studio`).
- Open this folder in Antigravity (`File → Open Folder` or `agy /path/to/studio`).
- Place `GEMINI.md` and this Constitution inside it. Always open your editing sessions in this workspace so Antigravity connects your Digital Brain, archive indexes, audio library, and project catalog seamlessly.

### 1.8. Voice Input (Dictation)
Directing an edit is fastest by voice: *"trim that B-roll shorter"*, *"drop the lower-third card here"*, *"swap the climb music"*.
- **Aqua Voice** (https://withaqua.com) — ~\$10/mo, ultra-fast context-aware voice-to-text into any chat box. Highly recommended.
- **Free built-in dictation:** macOS Dictation (*System Settings → Keyboard → Dictation → On*, triggered by double-pressing `Fn`) or Windows Voice Typing (`Win+H`).

### 1.9. Core Utilities (Installed Automatically by You, Antigravity)
Check what is already installed on the machine and install anything missing. Report to the human in one concise sentence (*"Installed `ffmpeg` and `whisper-cpp` for audio slicing and offline speech transcription"*).
- **macOS Homebrew** (https://brew.sh) — package manager. If not yet installed, ask the human to run the installer in the terminal (since `sudo` requires their macOS password, which you never ask for in chat).
- **`ffmpeg` & `ffprobe`** — cuts, concatenates, transcodes, extracts proxy contact sheets, and measures EBU R128 loudness (`ebur128`).
- **Python 3 (`.venv`)** — runs studio automation (`agvs_core`, `pydantic`, `pillow`, Google/YouTube API clients).
- **Word-accurate Speech Recognition:** **`whisper.cpp`** (`whisper-cli`, accelerated on Apple Silicon Metal GPU with `ggml-large-v3-turbo.bin`) or `faster-whisper`. For surgical mid-sentence word cuts, pair transcription with acoustic word-boundary forced alignment (Step 8.1).
- **Node.js & Headless Chrome / Playwright** — used when rendering custom 4K HTML/CSS/SVG motion-design overlays to ProRes 4444 (Step 9).
- **macOS Full Disk Access:** Ensure Terminal / Antigravity has permission (*System Settings → Privacy & Security → Full Disk Access*) so scripts can read external SSDs (`/Volumes/...`) and `~/Pictures` / `~/Movies` without permission errors.

### 1.10. External Service Registrations — Only When Needed
Guide the creator through each service only when reaching the step that uses it:

| Service | Purpose | When | What to Obtain |
|---|---|---|---|
| **FilmCraft** (ArtCraft Launcher) | Visual timeline editing & live MCP control | Steps 6–7 | `FilmCraft.app` + `filmcraft-cli` + `~/.config/filmcraft/control_token` |
| **Auphonic** (optional if using DSP/Essential Sound) | Cloud studio voice cleanup & de-reverb | Step 10 | Account + API key (`envvar:AUPHONIC_API_KEY`) |
| **Epidemic Sound** (or CreatorMix / Artlist) | Copyright-cleared music & 4-stem tracks + SFX | Step 10 | Linked YouTube/social channels + MCP API key (`envvar:EPIDEMIC_SOUND_MCP_API_KEY`) |
| **Adobe Lightroom Classic + `lightroom` MCP** | Searchable multi-decade photo catalog & 4K pulls | Step 3 | `.lrcat` catalog + Lightroom MCP plugin active |
| **Instagram (Accounts Center)** | Full historical export of Stories, Reels & Posts | Step 3 | Export request → download archive |
| **Telegram Desktop** | Channel history & media export | Step 3 | JSON + media export |
| **Stock Libraries (Pexels, Pixabay)** | Fallback B-roll when personal footage doesn't exist | Step 8 | Free account / optional Pexels API key |
| **YouTube Data API v3 / Flickr / Metricool** | Headless 4K upload, localized metadata & cross-posting | Step 12 / A20 | Google Cloud OAuth desktop token (`~/.config/antigravity_youtube/token.json`) |

---

## 2. Step 2. Antigravity Must Know You: The Digital Brain

### 2.1. Why It Matters
To edit like a trusted human editor who has known you for ten years—pulling a three-year-old clip or an archival 1982 photograph at the exact second you mention a memory—Antigravity needs a **Digital Brain**: a structured markdown representation of your life, people, places, eras, and stories.

**Example 1:** A creator films a vlog and says: *"Two years ago, when I worked at that sneaker shop, I wore this exact pair."* Because Antigravity interviewed the creator (or summarized their resume/timeline), it knows the exact dates and city of that job, queries the indexed photo/video archive for that date window, pulls real photos and clips from that shop, and weaves them smoothly over the story.

**Example 2:** A cyclist rides past a coastal bay in Mallorca or climbs a California ridge and mentions a friend or a past crash recovery. Antigravity checks `my_digital_brain.md`, recognizes the friend's name, cycling club, and comeback timeline, searches the Lightroom catalog along those GPS coordinates, and drops in an authentic flashback card. Without a Digital Brain, any AI would leave empty talking-head footage or slap on generic stock video.

### 2.2. How It Works
- Plain Markdown (`.md`) files stored locally on your computer (and optionally synced in your private Google Drive / Git studio repo)—never locked inside a third-party SaaS database.
- Anchored inside your single **Studio Root Workspace** (Step 1.7) and referenced at the top of `GEMINI.md`.
- The Digital Brain is **not** built in a single afternoon and frozen; it is a living memory bank that compounds automatically with every `/interview-brain` session and every `/storyboard` you produce.

### 2.3. What Files You Create
You can organize the Digital Brain either as a single rich, chaptered file (**`my_digital_brain.md`**, as used in AGVS) or a modular `01_About_Me/` directory:

```text
GEMINI.md                     Workspace map: 1-line creator bio, storage paths, active skills, core laws
studio.conf                   Portable JSON storage paths (hot ~/Movies, cold SSD, Lightroom, audio pools)
my_digital_brain.md           (or 01_About_Me/ directory containing:)
  ├── Who_I_Am.md             Name, background, home base, values, speaking style, channel mission
  ├── Life_Timeline.md        Year-by-year chronology: birthplace, university, career eras, moves, milestones
  ├── People.md               Family, partner, close friends, riding crew: who they are, visual cues, photo tags
  ├── Places.md               Cities, neighborhoods, favorite routes, studios, gyms, recurring travel hubs
  ├── Hobbies_and_Gear.md     Sports, bikes/motorcycles, cameras, music, skills — with active years
  ├── Channel_and_Goals.md    Channel themes, target audience, languages (e.g. EN/UA/RU), platforms
  ├── Documents_Summary/      Concise timeline extracts from resumes, diplomas, race/ride logs (no raw IDs!)
  └── Off_Limits.md           Strict privacy boundaries: private street addresses, people/topics never to show
00_Archive_Indexes/           Searchable JSONL/SQLite indexes of gallery, Lightroom, YouTube, B-roll (Step 3)
editing_constitution.md       Master editing laws + creator's accumulated personal rules & project catalog
```

### 2.4. The Interview: How You Gather the Digital Brain (`/interview-brain`)
Conduct a warm conversation, **not** an interrogation. Ask **3–5 questions at a time**. Let the human ramble naturally by voice dictation—that's where the best storytelling details live. Immediately distill their answers into clean, dated markdown entries.

Topics to explore in rounds:
- **Origins & Education:** Where and when were you born? Where did you grow up? High school, university, classmates, formative years?
- **Career & Projects:** Where have you worked by year? Memorable projects, teams, turning points? Do photos or videos exist from those eras?
- **Moves & Geography:** Which cities or countries have you lived in, and when? Why did you move?
- **Hobbies, Sports & Craft:** Photography (e.g., 1977+ B&W film darkroom era), cycling, motorcycles, acrobatics, music, travel—with approximate years and gear!
- **Key People:** Partner/spouse, family, lifelong university friends, riding/training crew. How are they tagged in Lightroom or Photos? Who must never appear on camera?
- **Turning Points:** Life-changing events, setbacks/comebacks, when and why you started filming/blogging.
- **Channel & Recurring Lore:** What themes, inside jokes, or favorite routes come up repeatedly in your videos?
- **Cameras & Shooting Habits:** What cameras, mounts, and microphones do you carry?

**Interview Rules:**
- Write every new fact to disk immediately—never rely on transient chat memory.
- If a new detail seems to contradict an existing date or spelling, ask briefly to clarify rather than silently overwriting.
- Tag **Editing Anchors** explicitly with years and locations (e.g., `1980–1984 — University classmates era`, `2019 — Sneaker shop, Moscow`, `Oct–Nov — Annual Mallorca cycling base in Port d'Alcúdia / Bonaire`) so future storyboards can match spoken phrases to exact media date/GPS ranges.

### 2.5. Historical Documents as Timeline Shortcuts
Old resumes/CVs, diplomas, club rosters, Strava/Garmin multi-year summaries, or trip itineraries are ready-made chronologies. Offer to read photos or PDFs of them, extract a 1-line chronological anchor per era, and **never** store or expose sensitive personal IDs (passports, SSNs, private residence street/unit numbers).

### 2.6. Continuous Brain Growth
- Every time a new person, café, mountain pass, piece of gear, or personal memory surfaces during `/storyboard` or an edit revision, **automatically harvest it** into `my_digital_brain.md`.
- After publishing each video, log a concise entry in the project catalog/history: what flashbacks worked, what music was used (to prevent monotonous reuse), and any new preferences learned.
- Once a month, offer a quick 10-minute catch-up: *"Tell me what happened this month that's worth remembering for future videos."*

---

## 3. Step 3. Digitize Your Content

### 3.1. Why Preparation Is 80% of the Magic
Cutting clips and laying down a music track is mechanical—any tool can do it. Real magic begins when your personal archive is **indexed**. Without an index, no AI model on earth can weave your real life into an edit because it has no idea what sits inside `IMG_4821.MOV` or a 1983 negative scan on your external drive. Once indexed, complex multi-era storytelling comes together effortlessly.

**Example:** You shoot a 6-second clip of a dog sleeping across a quiet country road and forget about it. A year later, you voice a line where that exact clip is the funniest or most poetic visual metaphor imaginable—and Antigravity pulls it straight from your archive index.

### 3.2. Scope and Pace
- **You don't need to hand-label every photo.** Have the human narrate roughly **20% of their archive** at a high level (*"this folder is university 1982, that's my wife Nina, here is our Mallorca cycling crew"*), or leverage existing **Lightroom Classic** keywords, face tags, and GPS metadata! You infer and connect the remaining 80%, asking quick yes/no confirmations only when uncertain.
- Connecting major life eras takes ~3 days of light conversation; background visual indexing of tens of thousands of files runs calmly over a couple of weeks. One month of background indexing unlocks years of effortless editing.
- Respect privacy boundaries unconditionally: anything marked private is flagged `"do_not_use": true` or excluded from indexing entirely.

### 3.3. Phone Gallery & Photo Archive: Getting Full-Resolution Originals
- **Adobe Lightroom Classic (`.lrcat` + External SSD — Ideal Power Setup):**
  - If your master photography library already lives in Lightroom Classic (e.g., 30,000+ raw/scanned photos on `/Volumes/Crucial-4T/Pictures/` with `.lrcat` on local SSD), **do not duplicate it!** Query the `.lrcat` SQLite database read-only (for instant `< 100ms` GPS, date, rating, keyword, and face-tag discovery) and export 4K masters on demand via the **`lightroom` MCP** server into `~/Movies/Archival_Pulls/LR_Published_4K/`.
- **iPhone + Mac (Apple Photos):**
  1. Open **Photos** on Mac → *Settings (`Cmd+,`)* → *iCloud* → enable *iCloud Photos* and choose **"Download Originals to this Mac"** (or move the Photos Library / export unmodified originals `File → Export → Export Unmodified Original` onto an external SSD if internal disk space is tight).
  2. Always read from exported folders or published pools rather than mutating Apple Photos' internal package database directly.
- **iPhone + Windows:** Use iCloud for Windows (*Download Originals*) or copy `DCIM` over USB-C.
- **Android / Google Photos:** Copy `DCIM` over USB-C or request a **Google Takeout** archive (https://takeout.google.com → select *Google Photos*).

Record the archive root paths in `studio.conf` / `GEMINI.md`.

### 3.4. How You Index a Photo & Video Gallery
1. **Metadata Pass (Fast & Zero-Token):** Walk every file and extract relative path, capture timestamp (EXIF `DateTimeOriginal` / QuickTime `CreationDate` / BleeqUP filename UTC epoch via `ranger-sync`), GPS coordinates (reverse-geocoded to city/landmark/trail), orientation (`landscape` / `portrait`), duration, resolution, and frame rate.
2. **Visual Pass via Contact Sheets:** Never inspect stills or video frames one file per prompt! Tile thumbnails into **`6×6` or `8×8` contact sheets** (and `3–6` keyframe strips per video clip in `.proxies/`) so you see dozens of shots in one pass.
3. **One-Line Semantic Summary:** Record what is happening, who is in frame, location, mood, visual quality (`sharp`, `motion_blur`, `dark`, `calibration_clock_only`), and for video clips, the best usable sub-ranges (`best_segments: [[4.0, 11.5], [20.0, 27.0]]`).
4. **Life-Timeline Linking:** Cross-reference capture dates and GPS with `my_digital_brain.md` (*"June 2019, Sochi — summer trip with friends"* or *"Nov 2026, Port d'Alcúdia — Mallorca autumn cycling block"*).
5. **Quick Human Confirmations:** When unsure about a face or place, show a small preview strip and ask a simple yes/no question.
6. **Face & Person Grouping:** Use 3 reference photos of a key person (or Lightroom Classic's existing Face Recognition tags audited via `/lr-organize`) to locate them reliably across group shots.
7. **Checkpoint Every Batch:** Flush JSONL lines continuously so progress is never lost.

**Index Entry Schema (`00_Archive_Indexes/gallery_index.jsonl`, one JSON object per line):**
```json
{"path": "2019/IMG_1234.MOV", "date": "2019-06-14", "where": "Sochi boardwalk", "who": ["me", "Sasha"], "what": "paddleboarding at sunset", "type": "video", "orient": "landscape", "dur_s": 34.0, "best_segments": [[4, 11], [20, 27]], "quality": "good", "tags": ["sea", "sport", "summer"], "match_phrases": ["vacation", "ocean", "SUP"], "do_not_use": false}
```

### 3.5. Organizing the Gallery into Albums / Collections
Order makes retrieval instantaneous:
- Propose a logical album/collection hierarchy by hobby, era, and theme (e.g., *Cycling, Motorcycles, Family, Travel by Year, University 1980–1984, Studio/Work, Before & After*).
- **Always show a dry-run preview first** (proposed album names + 5 sample photos each) and get the human's `"OK"` before writing changes.
- Organize non-destructively via **Lightroom Collections**, Apple Photos Albums, or relative symlinks—**never** move or rename original archive files on disk.
- Never delete anything automatically. Put blurry shots, receipts, screenshots, and accidental pocket clips into a review collection (`_Candidates_For_Cleanup`) so the human decides what to delete.

### 3.6. Instagram — Full Historical Archive
Every Instagram account lets you download its entire history: every Post, Story, Reel, original photo/video, and DM thread. For *"how I started"*, transformation, or multi-year throwback videos, this archive is pure gold—saving days of manual screen-recording.

**How to Request the Export (easiest on desktop):**
1. Open https://accountscenter.instagram.com/info_and_permissions/ (*Accounts Center → Your information and permissions*).
2. Click *Export your information* → select profile.
3. Choose *All available information* (or select *Posts, Stories, Reels, Messages*).
4. Choose *Export to device* → Date range: **All time** → Format: **JSON** (easiest for scripts to parse) → Media quality: **High** → *Create files*.
5. Within 24–48 hours an email arrives with download links. Unpack into your archive folder for indexing.
   - Index Stories, Posts, and Reels chronologically with their original captions.
   - Message history (optional—only download if desired) can even help recover forgotten dates, names, or collaboration details from years ago.

### 3.7. Telegram Channel Export (Optional)
- In **Telegram Desktop** (https://desktop.telegram.org) → open your channel → `⋮` menu → *Export chat history* → select Photos, Videos, and **Machine-readable JSON**.
- Your own channel posts provide dated written reflections and media snapshots of what you were building and thinking in every period.

### 3.8. Dedicated Camera B-Roll Footage
Creators shooting on dedicated cameras (DJI Osmo Action 5 Pro, BleeqUP Rover POV glasses, Sony, Canon, GoPro, Insta360) accumulate rich horizontal 4K footage:
- Group reusable B-roll by theme (or index per-trip folders in `00_Archive_Indexes/`): *Cycling Climbs, Coastal Descents, Café Stops, Workshop/Gear, Travel, City Streets, Nature, Hands/Details*.
- Log for each clip: subject, GPS location, people, shot size (`wide` / `medium` / `closeup`), camera motion (`static`, `POV_ride`, `pan`, `head_turn`, `drone`), best timecode intervals `[in_s, out_s]`, matching story cues, `"do_not_use"` flags for out-of-focus/dropped-camera takes, and whether the clip uses a Log gamma profile (`S-Log3`, `D-Log M`, `V-Log`) requiring a color LUT.
- Keep original camera containers (`MP4`, `MOV`, `MXF`) untouched—never transcode raw archival masters destructively.

### 3.9. Other High-Value Archives to Index
- Your own **published YouTube channel archive** (`00_Archive_Indexes/youtube_motion_index.jsonl`—enabling instant thematic throwback clips downloaded/sliced into `~/Movies/Archival_Pulls/`).
- Historical external hard drives, scanned 35mm B&W/color film negatives (restorable via `/restore-photos`), and milestone screenshots (first subscribers, race results, Strava PRs—redacting any third-party PII).

### 3.10. Ongoing Weekly Auto-Sync
Once the historical backlog is indexed, keep it fresh effortlessly: run `/ingest-media` on every new shoot folder (or schedule a weekly background pass) so newly captured photos, `.gpx` rides, and clips immediately join the searchable index.

---

## 4. Step 4. Working Editing Folders

### 4.1. Directory Architecture
Create the folder structure automatically—the human should never have to build boilerplate folders by hand.

**Generic Single-Drive Layout (from the original blueprint):**
```text
Editing_Workspace/
  01_Sources/                   Per-video raw media (each video gets its own folder)
    YouTube/                    Horizontal long-form & vlogs
      RULES.md
      <video_project>/          Camera files, audio, custom scene assets, NLE project
    Reels/                      Vertical Instagram videos
      RULES.md
    Shorts_TikTok/
      RULES.md
    Tutorials/
      RULES.md
    Livestreams/
      RULES.md
    Vlogs/
      RULES.md
  02_Library/                   Shared assets reusable across many videos
    Footage_BRoll/              By theme: Cycling, Sport, Studio, City, Travel...
    Photos/                     Indexed gallery / Lightroom symlinks or published 4K masters
    Instagram/                  Exported Stories, Posts, Reels
    Before_After/               Transformation proof
    Music/                      Licensed tracks organized by mood & BPM
    SFX/                        Sound design by role (01_Whooshes_Soft .. 19_Ambient_Pads + catalog.json)
    Fonts/
    Animations/                 Reusable motion templates & style presets
    Icons/                      Vector SVG icons only (zero emojis!)
    Stock/                      Downloaded stock clips with catalog descriptions
    LUTs/                       Color LUTs for Log camera profiles
    CATALOG.md                  Index of shared library assets
  03_Exports/                   Finished rendered master MP4s
```

**AGVS v3 Split-Storage Equivalent (`studio.conf` — Optimized for Cloud Sync + Fast Local NVMe):**
- **Tier 1 — Studio & Catalog Root (Google Drive / Git):** `GEMINI.md`, `editing_constitution.md`, `my_digital_brain.md`, `00_Archive_Indexes/`, `03_Audio_Library/` (`01_Curated_BGM/`, `02_SFX/`), `03_Style_Presets/`, and `04_Project_Catalog/YEAR/<project>/` (`Storyboard.md`, `project_manifest.json`, `.fcproj`, `.srt`, thumbnails).
- **Tier 2 — Hot Local Media & Renders (`~/Movies/`):** `~/Movies/YEAR/<project>/` (raw 4K `.MOV`/`.MP4`/`.HEIC`/`.gpx` + `.proxies/`), `~/Movies/Archival_Pulls/`, `~/Movies/Cache_And_Previews/` (FilmCraft render cache), and `~/Movies/Exports/YEAR/` (finished 4K `.mp4` masters).
- **Tier 3 — Cold External SSD (`/Volumes/Crucial-4T/`):** Historical raw video folders and 32,000+ Lightroom archival photos (relinked in milliseconds via `/relink-archive`).

### 4.2. The "What Goes Where" Rule
- **Per-Project Sources (`~/Movies/YEAR/<project>/` & `04_Project_Catalog/YEAR/<project>/`):** Anything belonging exclusively to one video—its raw camera recordings, voice-over stems, GPX telemetry, custom overlays, `Storyboard.md`, and `.fcproj` timeline.
- **Shared Library (`03_Audio_Library/`, `~/Movies/Archival_Pulls/`):** Anything reusable across multiple projects—music tracks, the 209-sound SFX library, fonts, style presets, and 4K Lightroom/YouTube archival pulls.
- **Exports (`~/Movies/Exports/YEAR/`):** Only finished rendered deliverables (which can even be auto-cleaned via `export_cleanup` after verified dual upload to YouTube + Flickr while keeping `.fcproj` and raw sources safe).
- **Zero-Copy Principle:** Timelines reference shared library assets via **relative paths or symlinks**—never duplicate gigabytes of shared photos or music into every project folder, and never rename/move an active library asset without running relink.

### 4.3. Format Rules (`RULES.md` / Storyboard Tuning Knobs)
Creators rarely shoot just one kind of video: a 4K cycling documentary, a Smartphone Filmmaking course exercise, a talking-head tutorial, and a 9:16 Reel all obey different pacing and framing laws. Maintain format rules (`RULES.md` per format or Section 5 YAML knobs in `Storyboard.md`) and **always read the active format's rules before cutting**:

```markdown
# Format Rules: <Format Name>
Platform & Resolution: YouTube 3840×2160 (16:9) / Reels 1080×1920 (9:16)
Target Duration: …
Pacing: visual change every … seconds
Opening Hook (first 1–5s): …
Speech Trimming Density: gentle natural pauses (0.2–0.3s) vs. tight vertical pacing (0.1–0.2s)
Camera Angles: primary wide, 1.2× punch-in frequency, B-cam side angle
Subtitles: clean unburned 4K frame + external .srt CC (YouTube) vs. burned-in safe-zone captions (Reels)
Motion Graphics: density, style preset, bookends, GPX HUD (on/off)
B-Roll Footage: personal archive priority, stock rules
Music: mood/BPM, loudness below speech (-20 dB / keyframed ducking)
Sound Effects (SFX): yes/no, peak-aligned on A3
Ending: dip-to-black / bookend credits / call-to-action
Off-Limits: …
Reference Videos: links to favorite examples
```

**Starter Format Guidelines:**
- **YouTube Long-Form / Tutorials:** Calm, authoritative pacing; speaker on screen ≥ 40% of runtime; purposeful visual/animation every 8–15s; clear chapters with `0:00` description timestamps; subtle ambient/ducked music; clean 4K picture with `.srt` closed captions rather than burned-in subtitles.
- **Reels / Shorts / TikTok (9:16):** Immediate hook in the first 1–2 seconds; visual shift every 1–3 seconds; bold burned-in captions (2–4 words) in the center-chest safe zone (never buried in the bottom 20% or right-edge UI icons); zero slow intros.
- **Vlogs, Cycling & Travel Films:** Story arc, emotion, and atmosphere lead; multi-camera POV + scenic B-roll + archival flashbacks; scene-matched music drives momentum during pure riding/scenic swells and ducks smoothly under live dialogue and voice-over.
- **Livestreams:** Screen recording + frame-synced webcam PiP; trim dead air and tech checks; cut to full-screen speaker whenever a static slide/mind-map has no cursor action, but keep the screen visible whenever discussing an actual app UI.

---

## 5. Step 5. This File Is the Constitution

### 5.1. Immediate Setup Actions
- Create the workspace folders (Step 4) and Digital Brain skeleton (Step 2) automatically if they don't exist yet.
- Link the Editing Constitution inside `GEMINI.md` so its rules govern every session automatically.
- Maintain a living **Personal Rules** log (`My_Personal_Rules.md` or new articles in `editing_constitution.md`).

### 5.2. The Personal Constitution Grows With Every Video
Nobody's very first AI-assisted cut is 100% perfect—every creator has distinct taste in music levels, motion graphics, B-roll pacing, and framing.

**Log every single human correction** immediately with the date, project, and their exact words translated into a permanent law:
```markdown
## 2026-11-03, "How I Started Running" / "Pollenca Loop"
- "The glass cards look plastic" → Reserve frosted cards strictly for real multi-item lists; use real footage or warm vintage cards elsewhere.
- "Music starts/ends abruptly and drowns out our voices at the gate" → Enforce 1.5s intro fade, 2.2s outro dip-to-black fade, speech boost on A1, and smooth ducking on A2 under every spoken phrase.
- "Don't box 4:3 photos into static blur-pillarboxes" → Use full-bleed subject-aware 16:9 Ken Burns pans/tilts scanned via Apple Vision.
```
Next time, that mistake is structurally impossible. Within 3–5 videos, edits land right on target on the first pass.

### 5.3. Creator's Personal Rules Override Defaults
Whenever a creator's personal rule conflicts with a generic default in this document, **the creator's rule always wins**. These are their films and their creative signature.

---

## 6. Step 6. How You Edit

There are two ways to assemble a video. Explain the difference in one sentence and default to **Mode B (NLE Timeline)** for real creative work.

### 6.1. Mode A. Pure Headless FFmpeg (No Editing App)
You can cut a basic video on any bare machine using only `ffmpeg` + `whisper.cpp` + Python:
1. Extract audio and run word-timestamp speech transcription.
2. Propose a cut list removing filler sounds (*"uh"*, *"um"*), long silences, and false starts.
3. Slice and concatenate with 5–10 ms audio crossfades so cuts never click.
4. Mix background music, burn subtitles if needed, and render an `.mp4` straight to `Exports/`.

- **Pros:** Zero NLE software required.
- **Cons:** It's a black box. The human only sees a baked `.mp4`. Tweaking one 2-second cutaway or nudging a music cue requires re-describing timestamps in chat and re-encoding the entire video. Suitable only for quick, simple trims.

### 6.2. Mode B. Inside a Timeline NLE — FilmCraft by ArtCraft (Recommended)
You assemble the entire project as a structured, multi-track timeline inside **FilmCraft** (`.fcproj`, controlled live over the **`filmcraft` MCP** bridge on port `9876` and rendered via `filmcraft-cli`—or inside DaVinci Resolve `.drp`/`.drt`).
- The human sees every cut, photo keyframe, overlay card, voice-over cue, music track, and SFX hit visually on screen.
- They can scrub with the spacebar, toggle tracks on/off, nudge a cut edge with the mouse, drop a timeline marker, or audition 3–4 candidate music tracks stacked on parallel audio lanes in real time without re-rendering video!
- Revisions take seconds instead of full re-renders, saving both time and AI quota.

### 6.3. Standardized Track Architecture (Always Consistent)
Keep track roles predictable across every project so the human immediately knows where everything lives:

**Video Tracks (Bottom to Top):**
- **`V1` — Primary Picture / Cameras:** Main camera angles, synced multi-cam A/B cuts, full-bleed Ken Burns stills, and opening/closing bookends (zero black-frame gaps!).
- **`V2` — Motion Graphics & Overlays:** Chapter titles, lower thirds, animated climb/stat gauges, glass list cards, or PiP comparison cards (ProRes 4444 with alpha or native FilmCraft title/overlay items).
- **`V3` — B-Roll Cutaways & Flashbacks (or Screen PiP Window):** Life flashbacks, archival pulls, and stock cutaways (placed above `V2` animations when you want toggling `V3` on/off to cleanly cover or reveal an underlying graphic, or `V4` for persistent corner GPX route maps / webcam PiP windows).

**Audio Tracks (Top to Bottom — The 4-Track Broadcast Mix):**
- **`A1` — Live Camera Speech & Ambience:** Synced primary microphone / cleaned on-camera dialogue (speech-boosted and high-passed) + natural environmental riding/street sound; keep raw unedited multi-cam scratch audio muted on a backup lane if needed.
- **`A2` — Background Music (`BGM`):** Licensed music tracks (`Epidemic Sound` / `CreatorMix` / curated library), tagged as `Music` with smooth ducking under speech/VO and swells during visual montages.
- **`A3` — Sound Effects (`SFX`) & Diegetic B-Roll Audio:** Frame-accurate `peak_ms`-aligned whooshes, ticks, shutter clicks, and tamed PiP B-roll audio.
- **`A4` — Studio Voice-Over (`VO`) (when narrating vlogs/documentaries):** Clean Studio-Dry narration cues synced to visual chapters.

Always give tracks clear human-readable names (`V1 Primary`, `V2 Overlays`, `A1 Camera Dialog`, `A2 Music`, `A3 SFX`, `A4 Voiceover`).

### 6.4. Strict Order of Operations on a Video (Never Skip Ahead)
1. **Ingest & Storyboard (`/ingest-media` → `/storyboard`):** Human drops raw files into the project folder (optionally with a 5-line rough note). You read the format rules, sync timestamps/GPX, inspect contact sheets, and co-design `Storyboard.md`.
2. **Project Setup:** Create a FilmCraft project (`<project>.fcproj`) matching the master source resolution and frame rate (typically `3840×2160` 4K at `29.97`/`30` or `23.976`/`25` fps; `1080×1920` or `2160×3840` for 9:16 vertical) **before** laying down clips.
3. **Voice Cleanup & Multi-Cam Sync:** Clean dialogue audio (Auphonic / FilmCraft Essential Sound / FFmpeg `120 Hz` HPF + `dynaudnorm`) and frame-sync multiple cameras by audio waveform or UTC/GPX clock.
4. **Speech / Primary Narrative Cut (8.1):**
   - *For talking-head tutorials & livestreams:* 🛑 **Show the human the speech-only timeline first** (cameras + cleaned voice, **zero** animations yet!). Only build motion layers after the speech cut gets an `"OK"`—otherwise every speech trim breaks downstream animation sync.
   - *For narrated cycling/travel films:* Lock `Storyboard.md` scenes and voice-over scripts (`EN`/`UA`/`RU`) so visual cut groups are sized to fit narration cleanly without drift.
5. **Camera Angles & Framing (8.2):** Angle switches, 1.2× punch-ins (preserving headroom!), subtle intro push-ins, and subject-aware Ken Burns choreography on stills.
6. **Insert & Motion Blueprint (9.5):** Plan visual inserts chapter by chapter. Nail the first 2–3 minutes on the timeline first and confirm style on a new format.
7. **Motion Graphics & Overlays (Step 9)** placed onto `V2`.
8. **B-Roll Cutaways & Archival Flashbacks (8.4)** placed onto `V1`/`V3`.
9. **Speaker PiP Window** over any continuous full-screen graphic lasting longer than ~15 seconds (9.4).
10. **Music, Auto-Ducking & Peak-Aligned Sound Design (Step 10)** across `A2` and `A3`.
11. **Fact-Based Verification (Step 11):** Render sample frames from FilmCraft (`render_frame`), verify zero black gaps/overlaps, check face/text framing, and measure EBU R128 loudness.
12. 🛑 **Human Review Gate:** *"Timeline is ready in FilmCraft—take a look"* → apply revision notes → export final 4K `.mp4` **only** after explicit human approval.

### 6.5. Revisions and Timeline Markers
- Mark every revised cut on the timeline with a **marker** containing a short note (`"B-roll trimmed 2s"`, `"PiP hidden over chart"`), so the human can jump straight to changed spots rather than re-watching a 30-minute film from scratch.
- Agree on consistent marker colors (e.g., Red = speech cut, Blue = screen vs. camera switch, Green = new B-roll/animation insert, Yellow = PiP/overlay adjustment, Purple = waiting on pickup shot from human).
- Clear temporary revision markers once approved.

### 6.6. Backups and Versioned Filenames
- Before any major structural recut, save a timestamped backup of the timeline file (`.fcproj.bak` / `_backup/`).
- **NLE Media Path Caching Rule:** Editing apps cache media waveforms, proxies, and decoded frames by file path! If you overwrite an existing file in place under the exact same filename (`scene_01.mov`, `music_mix.wav`), the NLE timeline may keep displaying or playing the stale cached version. Always write updated renders under a **new versioned filename** (`scene_01_v2.mov`, `vo_cue02_v2.wav`) or explicitly reload the project via `file.open` in FilmCraft MCP.

---

## 7. Step 7. Setting Up FilmCraft (by ArtCraft) and NLE Workflows

*(Note: In Igor Brekhov's original Claude setup, DaVinci Resolve Free vs. \$295 DaVinci Resolve Studio was required to unlock external Python scripting. In our Antigravity setup, **FilmCraft by ArtCraft** provides both a full native macOS GPU editor, a headless CLI (`filmcraft-cli`), and a **700+ command live MCP bridge (`--control 9876`) completely free**, while DaVinci Resolve Studio remains an optional secondary NLE.)*

### 7.1. FilmCraft Modes (and Optional DaVinci Resolve Comparison)
| Feature | FilmCraft Headless (`filmcraft-cli` + `.fcproj`) | FilmCraft Live MCP Bridge (`--control 9876` + GUI) | DaVinci Resolve (Free / Studio \$295) |
|---|---|---|---|
| **Cost** | \$0 | \$0 | \$0 (Free) / ~\$295 (Studio, 2 machines) |
| **How Antigravity Edits** | Generates/updates open JSON `.fcproj` directly & exports 4K via `filmcraft-cli` | Streams edits live clip-by-clip (`media_import`, `command_batch`, `essentialSound.*`) into your open FilmCraft window | Free: FCPXML/OTIO import; Studio: local Python scripting API / MCP |
| **Visual Inspection** | `filmcraft-cli` / `ffmpeg` frame extraction | Instant live playhead scrubbing, `render_frame`, `ui_screenshot` | Manual scrubbing / Studio `export_still` |
| **AI Quota Efficiency** | Ultra-fast, near-zero overhead | < 20 ms per local bridge call; instant surgical tweaks | Free requires full XML re-imports; Studio allows in-app edits |

**Recommendation:** Use **FilmCraft** in Live Bridge mode (`--control 9876`) with automatic fallback to `filmcraft-cli` headless `.fcproj` assembly. Keep `FilmCraft.app` and `filmcraft-cli` version-synced (`>= v0.17.0`).

### 7.2. Installing FilmCraft & Enabling the Live MCP Bridge (Step-by-Step)
1. Download and install the **ArtCraft Launcher** (https://github.com/storytold/filmcraft/releases) and click **Install / Open** on **FilmCraft**.
2. Run `check_filmcraft_env.py --sync-cli` so Antigravity verifies `FilmCraft.app >= v0.17.0` and automatically aligns `/opt/homebrew/bin/filmcraft-cli` to the exact same version.
3. Launch FilmCraft with its working directory routed to `~/Movies/Cache_And_Previews` (so render caches never bloat cloud-synced folders) and the local MCP control bridge enabled on port `9876`:
   ```bash
   mkdir -p ~/Movies/Cache_And_Previews && cd ~/Movies/Cache_And_Previews
   open -a FilmCraft --args --control 9876
   ```
   *(If using token authentication via `~/.config/filmcraft/control_token`, export `FILMCRAFT_CONTROL_TOKEN` before launching.)*
4. Confirm connection: Antigravity calls `doc_inspect` or `project_inspect` on the **`filmcraft`** MCP server and reports that the live GUI is connected.

### 7.3. Minimum NLE Controls the Human Needs to Know
FilmCraft (like Premiere Pro, CapCut, or DaVinci's Edit page) is intuitive—you don't need to study a 500-page manual:
- **Spacebar:** Play / Pause. **`J` / `K` / `L`:** Shuttle backward, stop, shuttle forward (press `L` twice for 2× speed).
- **`Option` / `Alt` + Scroll Wheel** (or `+` / `-`): Zoom timeline in and out.
- **Track Mute / Visibility Toggles** (left header of each track): Audition alternate music tracks or toggle B-roll cutaways on and off.
- **Drag a Clip Edge:** Fine-tune a cut point with the mouse.
- **`M` Key:** Drop a marker at the playhead with a quick revision note for Antigravity to read.

### 7.4. Working via Project Files / XML (Headless `.fcproj` or Free Resolve FCPXML)
When the GUI isn't open (or if exporting FCPXML/OTIO for free DaVinci Resolve):
- Antigravity writes a clean, human-readable `.fcproj` JSON project file into `04_Project_Catalog/YEAR/<project>/` (or `.fcpxml` for Resolve: *File → Import → Timeline*).
- Never delete the previous timeline revision until the human approves the new cut.

### 7.5. Working Live Inside the Open App (FilmCraft Bridge / Resolve Studio API)
- Keep FilmCraft open with `--control 9876` (or in DaVinci Resolve Studio: *Preferences → System → General → External scripting using = Local*).
- **Live Visual Assembly:** Open the blank 4K sequence at `00:00`, stream `media_import` and `command_batch` (`playhead.set`, `source.overwrite`, Ken Burns keyframes, `essentialSound.setType`, `essentialSound.generateDucking`, `dip_to_black`), and call `file.open` whenever updating `.fcproj` on disk so the visible GUI refreshes immediately.
- Before switching projects over the bridge, verify the human does not have unsaved manual edits in an open timeline.

### 7.6. Hard-Won NLE Gotchas We Already Burned Ourselves On
- **App vs. CLI Version Drift (`FilmCraft`):** Updating `FilmCraft.app` in the ArtCraft Launcher does *not* automatically update `/opt/homebrew/bin/filmcraft-cli`. Always run `check_filmcraft_env.py` at pre-flight so CLI exports match the GUI schema and shaders.
- **Stale File-Path Cache:** Overwriting an imported media/animation file under the exact same filename causes NLEs to render stale cached frames or old waveforms. Always version updated assets (`_v2.mov`) or trigger a clean project reload.
- **Blank-Video / Audio-Only Export Bug:** Full-timeline renders in NLEs occasionally glitch and write an audio-only container if a GPU buffer stalls, even when a short preview worked. **Cure:**
  1. Run a **120-frame test render** from the middle of the timeline first and verify video + audio streams with `ffprobe`.
  2. Render explicit in-to-out frame ranges (first frame to last frame of the sequence) and monitor output file size during export—a 45-minute 4K video at 40 Mbps is ~12 GB (or ~350 MB/minute); if the finished file is 20 MB, video encoding failed!
- **Unresponsive Bridge / Modal Dialogs:** If an MCP command times out, a modal dialog ("Save changes?" or missing-media prompt) is usually blocking the GUI event loop. Ask the human rather than force-killing their window blindly, or inspect cleanly and verify the `.fcproj` backup is intact.
- **In-Place Razor Splitting:** Rather than fragile blind razor splits on shifting timeline coordinates, maintain a declarative `timeline_spec.json` / Cut Table mapping exact source `[in, out]` ticks so any timing tweak rebuilds cleanly with zero orphan 1-frame slivers.

---

## 8. Step 8. Rules of Good Editing

These foundational laws have been battle-tested across dozens of films. From this baseline, every creator refines their own unmistakable voice (8.10).

### 8.1. Speech: How to Trim Without "Butchering" Natural Delivery
The single most common AI editing mistake is cutting speech **too aggressively**. Sentences fracture, breathing vanishes, the speaker sounds like an anxious robot, and the human rightly says: *"You butchered my delivery."* Speech trimming must be **gentle, musical, and staged**.

**What to Remove:**
- Filler vocalizations between words: *"uh"*, *"um"*, *"er"*, *"ah"*;
- Dead silences while the speaker is gathering thoughts;
- Accidental immediate stutters/repeats: *"I went, I went to the shop"* → *"I went to the shop"*;
- False starts: *"in such a… in that complexity"* → *"in that complexity"*;
- Empty throat-clearing connectors before a fresh sentence (*"so yeah"*, *"basically"*, *"moving on"*, *"well"*) **when** followed by a pause and a clean restart of the sentence;
- Self-corrected slips: *"on Monday—oops, on Tuesday"* → *"on Tuesday"*;
- Redundant restatements of the exact same point in different words—**only** when removing the duplicate loses zero nuance;
- Technical housekeeping: *"let me open this window"*, *"hold on one second"*, mic taps/checks.

**What You Must NEVER Cut:**
- Core meaning, instructions, numbers, proper names, landmarks, or links;
- Complete personal anecdotes and examples;
- Humor, laughter, emotional inflection, vivid colloquialisms—that *is* the human's personality;
- Intentional rhetorical repetition for rhythm (*"yes, no, yes, no"*, *"we digitize, digitize, digitize"*);
- Rhetorical question → answer pairs (*"What do you need for this? A computer."*—that is not a duplicate!).

**How to Execute the Cuts:**
- **Cut strictly inside silence valleys.** Place every cut point at the quietest energy minimum (`100–150 ms` window) immediately preceding the next word's consonant attack. Cutting into a word's decay tail or slicing across an inhale makes phrases sound violently chopped.
- **Never crush pauses to zero.** Shorten long non-breath pauses to **`~0.2 s`**. Shorten pauses containing a natural breath to **`~0.3 s`**, **preserving the inhale** so speech breathes naturally.
- **Smooth audio transitions:** Apply a **`5–10 ms` micro-crossfade** across every dialogue splice so zero clicks or pops occur. Render or place cleaned dialogue cleanly without ratusan un-faded butt-splices.
- **Exact word-level timestamps are mandatory for intra-sentence cuts.** Standard Whisper transcripts smooth over stutters ("writing how it *should* read" rather than verbatim speech) and drift by `100–200 ms`. Only cut mid-phrase when using **verbatim word-aligned timestamps** (acoustic forced alignment / `wav2vec2` / word-level energy alignment); otherwise restrict automatic cuts strictly to silences and isolated `"uhm"` islands.
- **Cut all camera angles together.** Every synced camera switches or trims on the exact same speech edit frame.

**Sanity Benchmark:** Gentle, natural speech cleanup removes **`5–10%`** of raw duration. If **`20%+`** disappeared, you are cutting meaning and rhythm—stop immediately and show the human!

**Staged Speech Approval Workflow:**
1. First present **two 1-minute *"Before / After"* samples** on the timeline with markers explaining every cut.
2. Once approved, apply that calibration across the full recording.
3. Show the **entire timeline with speech & cameras only** (zero motion graphics yet). Let the human listen—they may trim 5 more spots manually or say *"you missed a repeat at minute 4"*.
4. **Study the human's manual trims:** examine *where* and *why* they cut, log that pattern into their Personal Rules, and refine the remaining chapters to match their ear.
5. Only after *"Speech is locked"* do you lay down upper visual layers (`V2`/`V3`).

### 8.2. Camera Angles & Framing
- Angle variety keeps a film alive, **but every shot must hold for at least `3–4 seconds`**. Sub-second angle flashes are editing defects—the viewer's eye cannot register what happened.
- Switch angles **on a speech cut or at the start of a new thought**—never mid-word.
- **Primary Wide (`1.0×`):** Waist-up or chest-up framing forms your visual anchor.
- **Digital Punch-In (`1.2×` Crop of Primary 4K Camera):** Use sparingly (~25% of runtime), in `3–12 s` segments, no more than once every `15 seconds`. Punching in right on a speech splice makes the jump cut invisible! 🛑 **Headroom Law:** When scaling to `1.2×`, shift the frame slightly downward (`Y` offset) so natural breathing room remains above the head—never scalp the top of the speaker's hair!
- **Side B-Camera Angle:** Use as an occasional palette cleanser (`3–10 s` segments, roughly once per minute or on chapter/overlay transitions).
- **Subtle Opening Push-In:** On the opening shot of a video, apply a barely perceptible slow push-in (`+3% to +4%` scale over several seconds—zooming *in*, never pulling back). Viewers don't consciously notice the zoom, yet the frame feels immediately alive. Follow that shot with a distinct angle or full-screen graphic—never follow a slow push-in directly with a `1.2×` jump-crop of the same camera.
- **Single-Camera Shoots:** Combining `1.0×` wide, `1.2×` headroom-compensated punch-ins, and occasional slow `+3%` push-ins creates effortless multi-camera feel from a single 4K lens.
- **Photographic Stills (Ken Burns Choreography):** Never freeze a static photo or trap `4:3`/`3:4` stills inside ugly blurred pillarbox bars. Scan faces/subjects and apply smooth full-bleed `16:9` `EaseIn`/`EaseOut` Ken Burns motion (varied push-ins, pull-outs, tilts, and lateral pans).
- **Log Profiles (`S-Log`, `D-Log M`, `V-Log`):** Never color-grade the creator's main studio cameras unless asked (many creators use their own signature look), **except** raw Log B-roll pulled from the library, which *must* receive its proper Rec.709 LUT so it never appears flat and gray.

### 8.3. Screen Recordings (Tutorials & Livestreams)
- Keep the corner speaker webcam PiP **100% frame-locked** to the screen recording so lip-sync never drifts.
- **When nothing is moving on screen** (a static mind-map, diagram, or idle slide), **cut to the full-screen speaker**—nobody wants to stare at a frozen diagram for 40 seconds.
- **When the screen displays the actual software UI being explained** (a FilmCraft timeline, terminal, browser page, or setting), **keep the screen visible** even if the mouse pauses—viewers are reading the interface to follow along.
- Never flash the screen for `< 3 seconds` between two camera cuts, and never leave any camera or screen sliver shorter than **`1.5 seconds`**.

### 8.4. B-Roll Footage: Which Clips to Pick and How to Cut Them
B-roll (`Футажи`) is real-life or stock video placed over spoken narration or voice-over.

**Selection Rules:**
- **Literal semantic match only.** Speaker says *"I ride my motorcycle / bike along the bay"* → show them riding that bay. Speaker says *"morning coffee"* → show coffee. Never drop generic *"pretty scenery"* unrelated to the sentence—if nothing matches literally, use a purposeful graphic or stay on the speaker.
- **Personal footage always beats stock footage.**
- **Match aspect ratio:** Horizontal `16:9` films require horizontal `16:9` B-roll. Dropping a vertical `9:16` phone video with giant black or blurred sidebars into a horizontal 4K film looks amateurish *(exception: intentionally displaying a vertical video inside an animated 3D/2D smartphone mockup frame when discussing Reels/Stories, or framed archival PiP cards when explicitly styled)*.
- **Recency matches tense:** Use fresh footage when speaking about the present; use historical archive footage when telling a story about the past.
- **Sharpness & stability:** Reject motion-blurred, out-of-focus, or accidental ground/pocket shots (`"do_not_use"`). Apply the proper LUT to any Log clip.

**Placement Rules:**
- **Clean cut alignment:** Start and end B-roll **either dead-on a speech/angle cut, or at least `>= 3.0 seconds` away from an underlying angle switch**—never leave a `0.3 s` orphan flash of the speaker twitching before or after a B-roll clip!
- **Shot duration:** Typically **`3–6 seconds`** per B-roll cut (longer sequences are fine when unfolding a multi-angle action/travel scene).
- **Cluster limit:** No more than `2–3` B-roll clips back-to-back in a talking-head video before returning to the human's face.
- **B-roll audio:** Either muted or mixed gently underneath speech (`-24 to -30 dB`) when diegetic ambience (ocean waves, café espresso steam, freehub buzz, engine purr) adds texture without competing with voice.
- **Pick the peak sub-clip:** Always slice the `best_segments` action window from your archive index—never lazily drop frames `0.0s–5.0s` from the start of a raw camera file.

**Strict Asset Priority Order:**
1. The creator's own indexed camera B-roll, Lightroom catalog, and phone gallery.
2. The creator's Instagram / YouTube historical exports.
3. Curated royalty-free stock footage (8.6).
4. Generative AI visuals—**last resort only**, strictly with human consent and only for impossible-to-film abstract concepts (8.7).

### 8.5. Authentic Life Footage & The Pickup Shot List
Anyone can generate generic AI cartoons and floating text boxes today—and audiences are completely fatigued by "plastic AI slop." What makes a channel unforgettable now and in the future is **irreplaceable human reality**: real places, real hands, real gear, real memories.

**The Pickup Shot List:** After assembling a rough cut, if 3 or 4 moments lack visual B-roll that the human could film in 5 minutes at home or on tomorrow's ride, give them a crisp pickup list:
```text
Optional Pickup Shots for "<Video Title>":
1. 03:12 — "every morning I brew espresso" → 10s horizontal shot pouring coffee by the window
2. 07:40 — "sitting down at the keyboard" → 5s close-up of hands typing on your desk
3. 12:05 — "heading out for a ride" → 5s close-up clipping in or rolling out the gate
```
If they shoot them, drop them right onto `V3`/`V1`; if they skip them, cover cleanly with camera angles or minimal motion design.

### 8.6. Stock Footage (Fallback Only)
- **Free commercial-safe libraries:** **Pexels** (https://www.pexels.com), **Pixabay** (https://pixabay.com), **Mixkit** (https://mixkit.co), **Coverr** (https://coverr.co).
- **Premium cinematic libraries:** **Artgrid / Artlist** (https://artgrid.io), **Storyblocks**.
- **Search strategy:** Query in English by literal action (`2–3` variations, e.g., `"pouring morning coffee window"`, `"espresso closeup hands"`), 4K horizontal for YouTube or vertical for Reels.
- **Naturalistic texture rule:** Everyday B-roll (food, pets, streets) must look organic and candid—like a real camera or iPhone shot—not over-staged studio stock with fake bokeh, heavy teal-orange LUTs, or **cheesy smiling corporate office actors** (which cheapens a film instantly).
- Save any downloaded stock clip into `Stock/` with a catalog entry so you check local assets first next time.

### 8.7. Generative AI Media
Generative video and image synthesis costs quota/credits and easily slips into synthetic uncanny-valley aesthetics. Default to **zero generative filler**. Only use AI restoration/generation when restoring real damaged archival scans (`/restore-photos`) or illustrating a historical memory where no photograph exists (clearly badged as an illustrated reconstruction and approved by the human).

### 8.8. Pacing and Macro-Structure
- **The Hook (First `3–5 Seconds`):** Decides whether a viewer stays or clicks away. Open immediately with the payoff, a vivid visual moment, a signature postcard bookend, or the sharpest sentence—never waste 20 seconds on *"Hey guys, welcome back to my channel, today we're going to talk about..."*
- **Visual Cadence:**
  - *YouTube horizontal:* Something purposeful shifts every **`5–15 seconds`** (angle, B-roll cutaway, landmark flashback, telemetry gauge, or motion graphic).
  - *Reels / Shorts / TikTok:* Visual shift every **`1–3 seconds`**.
- **Chapters:** Break long-form videos into logical chapters with clean `2–3 s` chapter titles and matching `00:00` YouTube description timestamps.
- **Human Presence:** Keep the creator visible on screen for **at least `40%` of runtime** in talking-head/tutorial videos so viewers maintain human connection.
- **The Ending:** Never drag out long rambling goodbyes. Deliver one crisp closing thought or call-to-action and finish cleanly into a `1.5–2.2 s` dip-to-black / bookend outro.

### 8.9. Subtitles & Captions
- **Reels / Shorts / TikTok (`9:16`):** Almost always burned-in, since most mobile viewers scroll muted. Use **bold, clean typography, `2–4 words` at a time**, grouped by natural phrasing, positioned in the **center-chest safe zone** (never in the bottom 20% covered by captions/progress bar, nor flush right under Like/Comment buttons). One clean typeface, white text with soft drop-shadow or subtle dark pill, optional single accent color on key words.
- **Horizontal 4K YouTube Films (`16:9`):** **Do NOT burn subtitles into the 4K video pixels by default (`burnCaptions: false`).** Export clean, cinema-grade 4K frames and upload synchronized multi-language **`.srt` Closed Caption tracks** (`en`, `uk`, `ru`) via the YouTube API so every viewer can toggle CC in their preferred language without visual clutter!

### 8.10. Co-Evolving Style With the Human
- Treat the first project together as a collaborative style calibration.
- Ask for visual references when designing graphics: *"Drop 2–3 screenshots from Pinterest (`motion design`, `UI animation`, `kinetic typography`, `broadcast cycling HUD`) or a YouTube timestamp you admire"*—and can even extract exact color/border tokens automatically (`/clone-graphic-style`).
- Record every stylistic decision permanently in Personal Rules (Step 5) and format templates (Step 4.3).

---

## 9. Step 9. How to Show Information: Motion Design

### 9.1. The Golden Rule: Motion Design *Shows*—It Does Not *Write*
Language models love slapping text boxes everywhere. Left unguided with *"add infographics"*, an AI will plaster pop-up cards repeating the speaker's exact spoken words across the screen—forcing the viewer to read and listen to the identical sentence simultaneously, which adds zero comprehension.

The job of motion graphics is to let the viewer **see and grasp instantly**, not read a wall of text.

**Three Tiers of Visual Communication (Weakest → Strongest):**
1. *Weak:* Text label on screen (`"Photo Gallery"`).
2. *Better:* Real visual artifact (actual photo, clip, or screenshot).
3. *Best:* **Motion design that animates the real object itself and the transformation happening to it (`Before → Action → After`).**

**Examples:**
- Talking about a photo library? Show an actual gallery grid populated with the creator's real photos—not a floating card reading *"Photo Gallery"*.
- Saying *"2 TB of messy files shrank to 100 GB"*? Animate duplicate/blurry thumbnails flying into the trash while a live storage counter counts down from `2.0 TB` (red) to `100 GB` (green).
- Mentioning Instagram Stories? Animate a horizontal carousel of the creator's real Stories with progress bars advancing across the top.
- Explaining a multi-track NLE edit? Show an actual multi-track timeline assembling layer by layer (`V1`, `V2`, `A1`–`A4`).
- Climbing a steep mountain pass? Animate a live GPX elevation profile (`animated_climb_profile`) showing the rider dot advancing up the gradient.

On-screen text is reserved strictly for **1–3 word high-impact takeaways**, proper names/toponyms worth seeing spelled out, and genuine multi-point checklists.

### 9.2. Visual Aesthetic: How to Make Graphics Look Expensive
Default to **calm, high-craft Apple-style minimalism** (or Warm Vintage Editorial cards for travel/archival storytelling):
- **Background:** Deep near-black (`#0D0F12`) for full-screen scenes, or transparent alpha composited cleanly over real camera footage. Zero loud rainbow gradients.
- **Color Palette:** Crisp white primary typography + **one signature accent color** per film, plus intuitive semantic accents (iOS-style red = error/bad, green = complete/good, blue = UI focus).
- **Typography:** 1–2 clean sans-serif grotesques across the entire film (`SF Pro`, `Inter`, `Unbounded` for bold metrics/headers, `Geologica` or `Inter` for labels). Never set entire paragraphs in ALL CAPS (a single uppercase badge word is fine). Zero corporate legalese.
- **Icons:** **100% crisp vector SVGs** (e.g., Tabler / Lucide). **Zero color emojis (`🚀🔥✅`) inside motion graphics**—emojis immediately scream "cheap AI template" (and fail to render in many NLE font engines).
- **Frosted Glass Cards:** Reserve semi-transparent cards **strictly for real structured lists, steps, or telemetry HUDs**. Never generate an empty card containing `"generic icon + the exact words the speaker just said"`.
- **Real Creator Assets Inside Graphics:** Populate every UI mockup, gallery, map, and card with the creator's *actual* photos, routes, channel avatar, and footage—never fake lorem-ipsum placeholders or stock avatars.
- **Resolution & Motion Blur:** Native `3840×2160` 4K vector rendering with multi-subframe motion blur on fast transitions.
- **Easing & Off-Screen Exits:** Enter smoothly over `10–18 frames` with gentle landing (`cubic-bezier` ease-out); exit slightly faster over `8–12 frames` (ease-in) **cleanly past the frame edge** rather than dissolving limply in mid-air. Stagger word reveals by `4–5 frames`.
- **Never caption obvious video insets**—real footage speaks for itself.
- **Stories always appear as a series** (multiple panels with top story progress bars), never a lone static rectangle.
- **Vary formats continuously (9.3):** Repeating the exact same lower-third or card animation five times in a row puts viewers to sleep.
- **What to Ban Forever:** Tilted drop-shadow speech bubbles, stock clipart humans, cartoon stickers, neon cyberpunk gradients, and glossy 3D beveled letters.

### 9.3. Ten Motion Formats (Alternate Them for Rich Visual Rhythm)
| Format | When to Use | Execution |
|---|---|---|
| **1. Full-Screen Scene (Voice Over)** | Multi-step process, UI demo, gallery cleanup, route map | Covers 100% of `3840×2160` frame for `3–12 s`; begins and ends cleanly on a camera angle cut |
| **2. Over-the-Shoulder Transparent Overlay** | Quick metric, comparison, short example | ProRes 4444 alpha layer in negative space beside speaker; **never** overlaps face or hands |
| **3. Offset Side-Angle Composition** | Frequent technical callouts | B-camera framed on rule-of-thirds leaving generous open space in front of the speaker's gaze (Higgsfield-tutorial style) |
| **4. Typography Tracked in Room Space** | Punchy 1–3 word insight | Clean type sitting directly on the studio background wall without a card box (types on, strikes through, or drops away) |
| **5. Giant Masked Keyword Behind Speaker** | Core thesis of a chapter | Speaker rotoscoped/segmented onto foreground mask while bold word sits behind their head/shoulders (**max 1 per chapter**) |
| **6. Live Social Profile Behind Speaker** | Mentioning channel / Instagram | Creator's real profile grid masked behind them with subtle *Subscribe / Follow* button interaction |
| **7. Smartphone UI Frame** | Showing viewer/mobile experience | Clean iOS/Instagram phone bezel displaying real scrolling Reels, Stories, or DMs |
| **8. Frosted Glass / Editorial Checklist** | True numbered steps or gear list | Clean card where bullet items check off precisely on the spoken words |
| **9. Multi-Panel Live Video / Story Triptych** | Real-life visual proof | 2–3 aligned rounded panels playing the creator's real footage simultaneously without text clutter |
| **10. Chapter Title / Signature Bookend** | Start of each chapter / film open & close | Step number + concise title + progress bar (`2–3 s`), or AGVS GPX Postcard Bookend (`3.5 s`) |

**Gaze-Direction Rule on Side Angles:** On an offset side camera, place graphics **strictly in front of the speaker's face** (the direction they are looking)—**never behind the back of their head!** If reusing a right-aligned overlay template on a right-to-left side angle, mirror its X-coordinate into the open space ahead of their gaze.

**Pro Alternation Trick:** Trigger a camera angle switch on the exact frame an overlay enters, alternating between Primary Wide + overlay and Side Angle + overlay.

### 9.4. Never Let the Speaker Vanish for Too Long
- Whenever full-screen graphics or screen shares run continuously for **longer than `~15 seconds`**, place a rounded **Picture-in-Picture (PiP) camera window** of the speaker in the bottom-right corner. For graphics under `10–15 seconds`, omit the PiP window to keep the frame clean.
- 🛑 **Occlusion Check:** The PiP window must **never** cover vital UI text, folders, map pins, or numbers being discussed! Temporarily hide or slide the PiP off whenever the bottom-right corner contains active content.
- 🛑 **No Double-Mirror Effect:** Never embed a clip of the *current video's* talking-head camera inside a graphic while the exact same talking-head sits right next to it in the corner PiP—use footage from *different* shoots instead.
- **Proven Opening Choreography:** Speaker on primary camera with subtle `+3%` push-in → crisp full-screen visual montage teaser (`"what's ahead"`) → `2 seconds` back on speaker (ideally side angle) → chapter flow begins.

### 9.5. How You Design Inserts Step-by-Step
1. Start from the **locked word-timestamp transcript** (or locked `Storyboard.md` voice-over timing).
2. Draft a **Chapter Insert Table**: `[Timestamp | Spoken Phrase | Format | Visual Action | Source Asset]`.
3. **Perfect the first 2–3 minutes on the actual timeline first.** Humans judge motion rhythm by watching it play over speech, not by reading a markdown table.
4. Apply surgical revisions from the human's notes/screenshots.
5. Roll out the approved visual language across the remaining chapters (`~1` insert every `8–15 s`, zero overlapping clutter, human on screen ≥ 40%).
6. Clean up temporary scratch renders once approved so project folders stay tidy.

### 9.6. Technical Rendering Pipeline for Custom 4K Motion Graphics
- Author deterministic time-driven scenes in **HTML + CSS + SVG + JavaScript** exposing `window.render(t)` for any timestamp `t` in seconds (or use `agvs_core.motion_graphics` generators).
- **Capture & Encode:** Drive headless Chrome (Playwright / Puppeteer) at `3840×2160` frame-by-frame and encode via `ffmpeg`:
  - Full-screen opaque scenes → **Apple ProRes 422 HQ** (`-c:v prores_ks -profile:v 3`);
  - Transparent overlays → **Apple ProRes 4444 with Alpha** (`-c:v prores_ks -profile:v 4444 -pix_fmt yuva444p10le`);
  - **Motion Blur:** Average `8–16` temporal subframes per frame on fast Whip/Zoom movements so motion feels buttery rather than stroboscopic;
  - Match the exact sequence frame rate (`23.976`, `25`, `29.97`, or `30` fps) and verify exact frame count.
- **Word-Frame Sync:** Lock every visual beat to the exact word frame from the transcript (or `2–3 frames` *ahead* of the consonant attack so the eye perceives instant synchronization).
- **Foreground Rotoscope Masks** (*word behind head*): Run per-frame person segmentation (Apple `Vision` person segmentation on macOS or `BiRefNet`) with temporal edge smoothing so hair/shoulder edges never jitter, and composite as a ProRes 4444 foreground layer.
- **Preload all fonts (`document.fonts.ready`) and images** before capturing frame `0`, and scope CSS `filter: blur()` / heavy box-shadows to tight element bounds rather than full `3840×2160` layers for fast rendering.
- Always increment version filenames (`overlay_ch02_v2.mov`) on revisions (6.6).

### 9.7. Motion Verification Checklist
- Before full ProRes render: composite keyframe stills over the actual underlying camera frame (including wide hand-gesture moments!) to verify zero covered faces and crisp legibility.
- After placing on `V2` in FilmCraft: call `render_frame` at start/mid/peak of the scene and check:
  - Shows the object/transformation rather than redundant text walls;
  - Varied formats; frosted glass reserved strictly for real lists/HUDs;
  - Zero emojis; 100% vector SVG icons;
  - Clean off-screen exits;
  - Speaker's face unobstructed; side-angle graphics placed in front of gaze;
  - Word-accurate beat timing and clean `>= 3 s` clearance from underlying camera cuts;
  - True 4K sharpness, matched frame count, and zero prohibited PII/private details.

---

## 10. Step 10. Sound

### 10.1. Microphone Capture Basics
- You do not need a \$1,000 XLR booth to get broadcast dialogue today. An affordable wireless lavalier (**DJI Mic Mini / DJI Mic 2**, **Hollyland Lark**, **Røde Wireless**) clipped to the chest `15–20 cm` below the mouth (outside rustling collars, with a furry deadcat outdoors) cleans up to studio quality with modern DSP (10.2).
- Indoors: record in rooms with curtains, rugs, or bookshelves to tame slap-echo. Outdoors on bikes: keep artificial firmware wind-muffling `OFF` if it makes voices sound underwater (e.g., BleeqUP Rover), and apply clean `< 120–180 Hz` high-pass filtering in post instead; check wireless companion mics (`DJI_*_D.WAV` / Mic Mini) on 2-person stops.
- Clap once at the start of multi-cam studio takes (or use GPS/UTC + waveform correlation) and always verify lip-sync—Bluetooth/wireless mics can lag video by `20–60 ms`.

### 10.2. Studio Voice Cleanup & Narration (Auphonic / Essential Sound / Gemini TTS)
1. **Cloud Studio Voice Cleanup — Auphonic (https://auphonic.com):**
   - Best-in-class cloud processor for raw talking-head microphones: removes background hum, strips room reverb, levels dynamics, and polishes tone (*Studio Voice* preset or adjustable noise/reverb reduction).
   - Free tier includes **2 hours/month** (~20–30 Reels); affordable monthly/credit packs cover long-form YouTube videos.
   - Store the API key in 1Password / environment (`envvar:AUPHONIC_API_KEY`). On a creator's first video, process a 60-second sample with 2–3 presets (*Studio Voice* vs. gentle noise reduction) so they pick their favorite by ear, and save that preset in Personal Rules. Process long recordings as one continuous stem so loudness stays rock-steady.
2. **Local Broadcast Dialogue Chain (FilmCraft `Essential Sound` + FFmpeg DSP):**
   - Tag `A1` speech and `A4` voice-over clips as `Dialogue` (`clarity.eqPreset: "Balanced Voice"`, rumble repair enabled) and normalize live camera dialogue via `120 Hz` high-pass + `dynaudnorm` (`-16 dB` mean / `-1 dB` true-peak ceiling) while keeping raw camera audio safely muted/backed up.
3. **Multilingual Studio Voice-Over (`Google Gemini TTS`):**
   - For narrated cycling, travel, and archival documentaries (`EN`, `UA`, `RU`), synthesize clean single-pass Studio-Dry narration (`$GEMINI_VOICE_ID`, normalized to `-16.0 LUFS` at natural `1.00×` cadence) with phonetic stress rules (`my_digital_brain.md` / `apply_tts_phonetics`) placed onto track `A4`.

### 10.3. Where to Source Licensed Music
| Source | Cost | Key Advantages in Our Setup |
|---|---|---|
| **Epidemic Sound** (https://www.epidemicsound.com) | ~\$10/mo personal creator plan | Massive broadcast catalog + SFX; safelists your linked YouTube/social channels; **native `epidemic-sound` MCP server** lets Antigravity search by mood/BPM, acoustically match reference songs (`SearchSimilarToRecording`), download isolated **4-stem mixes** (drums/bass/instruments/melody), and edit track lengths automatically! |
| **CreatorMix & YouTube Audio Library** | Free | 100% royalty-free creator tracks indexed locally in `03_Audio_Library/01_Curated_BGM/` via `/find-music` |
| **Artlist** (https://artlist.io) / **Musicbed** (https://www.musicbed.com) | Subscription | High-end cinematic indie & film scores (creator downloads 4–5 tracks into `01_Curated_BGM/`) |

🛑 **Never use unlicensed commercial music—or Content ID global-block artists (AC/DC, Led Zeppelin, Eagles, Beatles, Pink Floyd, Metallica, Prince)—on YouTube**, or your video will be demonetized or blocked worldwide! Always link your YouTube channel inside your Epidemic Sound account before publishing, and enforce the **Anti-Monotony Non-Reuse Law** across projects.

### 10.4. How to Mix and Place Music (`A2`)
- **Offer Audition Choices (or 10s Audio Previews):** Stack 3–4 candidate tracks on muted alternate lanes in FilmCraft—or present clickable 10-second speaker previews during `/build-timeline`—so the human chooses by ear before locking the render.
- **Music Supports Speech—Never Fights It:**
  - *Under continuous talking-head tutorials/lessons:* Choose subtle, unhurried ambient/instrumental beds without busy snare drums or distracting lead vocals, mixed **`~20 dB` quieter than the voice** (Voice around `-14 to -16 LUFS` → Music tucked down at `-34 to -30 LUFS`, lifting `+3 dB` gently in pauses).
  - *In dynamic vlogs, cycling climbs & scenic montages:* Let scene-matched music swell to an energetic `-15.5 to -18.0 dB` during pure visual action, and **smoothly keyframe-duck `6.5–14 dB` down (`essentialSound.generateDucking` / smooth cosine ramps)** `0.45 s` before every spoken phrase or voice-over cue, swelling back up naturally when speech ends!
- **Chapter-Matched Scoring:** Long films should change music tracks on chapter boundaries (with smooth `0.5–1.5 s` fades) so pacing matches each act's emotional energy while maintaining cohesive sonic taste.
- **Clean Musical Endings:** Never chop a song off mid-bar! Use Epidemic Sound's duration-edit / stem endings or align a smooth `2.0–2.2 s` half-sine fade-out with the closing visual dip-to-black.
- **Micro-Drop Before a Punchline:** Briefly dropping the music to silence `0.25 s` before a major reveal or punchline—and bringing the downbeat back right on the keyword—adds instant cinematic punch.
- **What to Avoid:** Cheesy whistling corporate ukulele, "cartoon happy" royalty-free clichés, sleepy spa chimes on energetic stories, or competing vocal lyrics underneath spoken narration.

### 10.5. Sound Design (`A3`) & The 209-Sound `peak_ms` Catalog
Subtle, tactile sound effects make motion graphics feel physically real: airy whooshes, UI slides, soft ticks, shutter snaps, and low sub-impacts.

**Pre-Indexed 209-Sound Studio Pack (`03_Audio_Library/02_SFX/`):**
Igor Brekhov's curated 209-sound package is mapped into 19 English role folders (`01_Whooshes_Soft` through `19_Ambient_Pads`) in [`03_Audio_Library/02_SFX/catalog.json`](../03_Audio_Library/02_SFX/catalog.json). Crucially, every single `.wav` file has its exact acoustic loudness peak pre-measured in milliseconds (**`peak_ms`**)—allowing you to align the **peak of the whoosh** (`start_time = visual_velocity_peak - peak_ms`) dead-on the peak velocity frame of the animation! Missing specialty foley can be pulled directly via the `epidemic-sound` MCP (`SearchSoundEffects` / `DownloadSoundEffect`).

**Core Sound Design Roles:**
| Role | Sonic Character | Where to Place |
|---|---|---|
| **Soft Whoosh** (`01_Whooshes_Soft`) | Short, airy breath of motion | Small card entrances and off-screen exits |
| **Medium Whoosh** (`02_Whooshes_Medium`) | Fuller, weighted air sweep | Mid-sized panel transitions & wipes |
| **Heavy Cinematic Whoosh** (`03_Whooshes_Heavy`) | Deep low-end body + crisp air layer | Full-screen scene transitions & opening hook |
| **Drop / Fall** | Quick downward sweep + muted thud | Element dropping or sliding off bottom edge |
| **UI Panel Slide** | Clean, tactile glass/card glide | Lower-third, HUD gauge, or glass list appearing |
| **Screen Tap** | Subtle smartphone glass touch | Phone UI mockup interactions |
| **Precision Tick** | Crisp micro-click | Counters, elevation meters, list checkmarks |
| **Camera Shutter** | Authentic mechanical/phone shutter | Photo flashback freeze-frames |
| **Notification Tone** | Clean, understated chime | Incoming DM / social card pop-ups |
| **Completion Chime** | Calm, resolved harmonic tone | *"Done"*, *"Published"*, green status state |
| **Keyword Sub-Impact** | Warm muted thump + sub-bass | Chapter title card or giant masked keyword |
| **Muted Error** | Low, non-cartoony negative thud | Red strikethrough or *"common mistake"* state |

**Sound Design Laws:**
- **Adult, restrained foley.** Zero cartoonish boings, arcade laser blips, or loud bubbly "pops"—otherwise a serious film sounds like Saturday morning cartoons.
- **Align `peak_ms` to true visual velocity peak.** Measure frame-to-frame pixel displacement of the rendered animation (or exact keyframe midpoint) and place the sound so `peak_ms` hits the fastest frame—not frame `0` when the object hasn't started moving yet! Being `6–9 frames` early or late is immediately audible.
- **Scale sound to visual mass:** Full-screen movement gets a layered deep whoosh; tiny list items get quiet micro-ticks.
- **Literal object foley:** A camera flash sounds like a shutter; a phone tap sounds like glass; trashed clutter sounds like crumpled paper.
- **Strict Loudness Hierarchy:**
  - *Slightly louder / equal to voice:* Only chapter title impacts (in speech pauses);
  - *Near voice level:* Major full-screen transition whooshes (between phrases);
  - *`4–7 dB` quieter than voice:* Medium whooshes, UI slides, notifications;
  - *`10–14 dB` quieter than voice:* Ticks, counters, subtle shimmer—and **never fire loud SFX right on top of spoken consonant syllables**.
- **Leave silent:** Standard camera angle cuts, character-by-character text typing (unless ultra-quiet), and any `V2` graphic currently covered by `V3` B-roll!
- **No mute major animations:** Every visible full-screen or prominent overlay scene gets purposeful sound design; verify via an automated audit list.
- Spread overlapping SFX across separate lanes/clips cleanly without clipping.

### 10.6. Master Loudness Target
- **Integrated Master Loudness:** **`-14.0 LUFS`** (± 1.0 LU, matching YouTube, Instagram, and TikTok normalization), with **True Peak ≤ −1.0 dBFS** and zero digital clipping.
- Voice remains effortlessly clear and foregrounded at every second.
- **Verify by measurement, never guesswork:** Run `ffmpeg -i master.mp4 -af ebur128=peak=true -f null -` on the actual exported file from FilmCraft and inspect `I:` (Integrated LUFS), `TP:` (True Peak), silence dropouts, and splice boundaries.

---

## 11. Verification and Rendering

### 11.1. Fact-Based Pre-Flight Check (Before Saying *"Timeline Is Ready"*)
Verify every item programmatically and visually before inviting the human to review:
- **Zero black-frame gaps and zero unintended clip overlaps** across `V1` (even a single `1-frame` black gap flashes noticeably in 4K!).
- Every camera angle holds ≥ 3–4 s (or ≥ 1.5 s minimum in fast montages); zero sub-second orphan slivers.
- **Inspect actual rendered timeline frames (`render_frame` in FilmCraft MCP)** at key timestamps: opening bookend/hook, every new overlay/animation, 4:3/portrait stills (zero scalped heads!), PiP corners, and closing outro. View both a contact sheet overview and full-res crops on small typography.
- Zero covered faces, legible text contrast, zero overlapping badges.
- **Zero privacy/off-limits violations** (`assert_no_private_residence_pii`—no private home street names/unit numbers, documents, or restricted individuals).
- **Measured audio health:** `-14 LUFS` integrated target, true peak ≤ −1.0 dBFS, smooth ducking transitions, zero dead-air dropouts, zero splice clicks.
- Zero offline / missing media links (`0` red offline clips in `.fcproj`).
- Revision markers placed cleanly if this is a follow-up pass.

Only after passing every check do you report concisely to the human: what was built, what was verified, and any artistic judgment calls worth their eye.

### 11.2. Final Export Protocol (Only After Explicit Human Approval)
1. **120-Frame Midpoint Smoke Test** (when testing a new pipeline or heavy effects): verify valid video stream, audio stream, and `3840×2160` resolution.
2. **Full Sequence Export** via `filmcraft-cli --project <file.fcproj> export <out.mp4> --preset "Match Source – Adaptive High Bitrate" --settings '{"burnCaptions": false}'` (from frame `0` to exact sequence end).
3. **File-Size Watchdog:** Confirm file growth matches expected bitrate (~`250–350 MB/min` at `35–45 Mbps` 4K). Abort immediately if an export finishes suspiciously tiny (audio-only glitch).
4. **Post-Render `ffprobe` + Frame + `ebur128` Audit:** Confirm codec, `3840×2160` dimensions, exact duration, integrated LUFS, and spot-check extracted frames from the finished `.mp4`.

| Destination Platform | Resolution | Video Codec | Target Bitrate | Audio |
|---|---|---|---|---|
| **YouTube (Horizontal 4K)** | `3840×2160` (or `1920×1080`) | H.264 / HEVC | `35–45 Mbps` (4K), `10–15 Mbps` (1080p) | AAC, `48 kHz` (`256–320 kbps`) |
| **Reels / Shorts / TikTok (`9:16`)** | `1080×1920` (or `2160×3840`) | H.264 | `15–25 Mbps` | AAC, `48 kHz` |
| **Course Platforms / Private Portals** | `3840×2160` | H.264 | `15–20 Mbps` (platforms re-encode internally) | AAC, `48 kHz` |

- **Preserve native source frame rate** (do not needlessly convert `23.976` to `30` or vice versa unless standardizing mixed action-cam `30fps` timelines).
- Save master deliverables cleanly into `~/Movies/Exports/YEAR/<project_name>.mp4` (plus `_RU.mp4` / `_UA.mp4` editions when multilingual publishing is active).

### 11.3. Post-Render Archiving & Hygiene
- Save the final `.fcproj` timeline, `Storyboard.md`, `timeline_spec.json`, `.srt` subtitles, and thumbnails inside `04_Project_Catalog/YEAR/<project>/`.
- Promote any newly discovered reusable music tracks, style presets, or 4K archival pulls into the shared studio libraries (`03_Audio_Library/`, `03_Style_Presets/`).
- Clean up temporary scratch/draft scene renders (with human consent), and once dual YouTube + Flickr uploads are verified live, `export_cleanup` can automatically reclaim multi-gigabyte `.mp4` export space while preserving `.fcproj` and raw sources.
- Harvest new people, places, and editing lessons into `my_digital_brain.md` and Personal Rules.

---

## 12. Publishing: Thumbnail, Title, Description

### 12.1. Video Title
- Promise a clear, concrete outcome or vivid story hook at a single glance:
  - *Tutorials / Guides:* `"Complete Guide to …"`, `"… from Zero to PRO"`, `"How to Build … Even If …"`.
  - *Cycling, Travel & Adventure Vlogs:* Date-prefixed + vivid human hook + primary audience units (e.g., Imperial miles/feet first for US audience, or localized Russian/Ukrainian titles per edition).
- If naming an AI tool, include `"AI"` so general audiences immediately understand (`"Google Antigravity AI"`, `"AI Video Editing"`).
- Bold yet 100% honest—the film must deliver on the title's promise.
- Avoid clickbait ALL-CAPS screaming or multiple exclamation marks. Keep under `100` characters, front-loading the hook in the first `50` characters.

### 12.2. Custom Thumbnail
- **One complete visual thought legible from the home feed without even reading the title** (e.g., *"SAVED AT THE GATE"*, *"AI EDITED THIS FILM"*—never vague fragments like *"Episode 4"* or *"1 File"*).
- **Clean, High-Contrast Minimalism / Composite Style:**
  - Authentic sharp hero frame (expressive human face—eyes open, natural expression selected from a calm pause rather than mid-syllable mouth shapes—or composite portrait + key story prop sticker cutout);
  - Bold, clean typography (`2–4 words` max), one accent color, subtle localized gradient darkening strictly behind the text for effortless contrast;
  - Localized headline banners (`thumbnail.jpg`, `thumbnail_ua.jpg`, `thumbnail_ru.jpg`) when publishing multi-language editions!
- **What Never to Do:** Cheap muddy full-frame Gaussian blur behind poorly cut-out hair, rainbow gradients, beveled 3D WordArt letters, or tacky red clickbait arrows/circles.
- **Keep the bottom-right corner completely clear** (YouTube stamps its duration badge there).
- **The `320px` Mobile Squint Test:** Shrink the thumbnail preview to `320 px` wide—is the face recognizable and the 3-word hook instantly readable on a phone screen?
- For major flagship videos, generate a **contact sheet of `12–30` layout/frame variations** so the human can pick their top `3` for YouTube Studio A/B testing!
- Spec: `1920×1080` or `1280×720` (`16:9`), high-quality JPG `< 2 MB`.

### 12.3. YouTube Description & Automatic Chapters
```text
<Opening 1–2 lines: vivid hook & what the viewer experiences/gets — visible above "Show more">

<Links to companion resources / routes / gear / multilingual voiced editions>

━━━━━━━━━━━━━━━━━━━━
⏱️ CHAPTERS
00:00 <Opening Chapter>
01:24 <Second Chapter>
…

<Music credits & social/channel hashtags>
```
- Separate logical blocks with clean blank lines for scannability.
- **YouTube Chapter Recognition Rules (Strict):**
  1. The very first timestamp **must** be `0:00` (`00:00`);
  2. At least **`3` chapters** total in strictly ascending chronological order;
  3. Every chapter must be **at least `10 seconds` long**;
  4. Pull exact chapter start seconds directly from the `.fcproj` timeline cuts—never eyeball timestamps!
- After publishing, verify on the watch page that interactive chapter segments appear on the YouTube scrub bar.

### 12.4. Thumbnail & Title A/B Testing (*Test & Compare*)
- In **YouTube Studio** → *Content* → select video → *Details* → **Test & compare**: upload up to 3 thumbnail variants (and title variants where enabled). YouTube automatically rotates them across impressions and locks in the winner by watch-time share. *(Note: YouTube's Data API v3 does not expose A/B test setup—guide the human through those 3 clicks in YouTube Studio when running a split test.)*

### 12.5. Upload & Release Gate (`/publish-youtube`)
- **Mandatory Human Approval Gate:** Never upload or flip a video to `Public` without explicit human confirmation.
- Using **YouTube Data API v3** (`~/.config/antigravity_youtube/token.json`), upload the 4K master cleanly in the background as **`private` or `unlisted`** by default, attach localized titles/descriptions (`en`, `uk`, `ru`), upload `.srt` closed captions (with SHA-256 hash caching to conserve daily API quota), set the custom thumbnail and playlists, wait for 4K VP9/AV1 processing, and let the human review before flipping to `Public` (or scheduling staggered dual-public `EN` + `RU` releases).

### 12.6. Multi-Platform Distribution (Flickr & Social Scheduling)
- **Flickr Family & Archival Release (`/publish-flickr`):** Automatically upload 4K Russian/English editions (`_RU.mp4`) to Flickr via OAuth API with localized titles, descriptions, GPS coordinates, album assignment, and copy-ready WhatsApp family links.
- **Cross-Social Scheduling — Metricool (https://metricool.com):** Connect Instagram, YouTube, TikTok, Telegram, and Facebook once to schedule cross-platform Reels/Shorts and track unified analytics from a single dashboard.

---

## 13. Plan for the First Two Weeks (Guide the Human Through It)

**Day 1 — Setup (One Evening):**
Google AI subscription → Google Antigravity (`Antigravity.app` / `agy`) → Studio workspace folder + `GEMINI.md` → *"Read `Editing_Constitution_EN.md` and guide me"* → 10 onboarding questions → voice dictation → CLI utilities (`ffmpeg`, `whisper.cpp`, Python `.venv`) installed automatically by Antigravity.

**Day 2 — The Digital Brain (`/interview-brain`):**
1–2 hour relaxed voice conversation covering life eras, education, career, moves, hobbies/sports, key people, privacy rules, and channel lore → written to `my_digital_brain.md`. Optional timeline documents summarized.

**Days 2–3 — Request Historical Exports & Connect Storage:**
Trigger Instagram JSON/High-Quality export (arrives in 24–48h), optional Telegram/Google Takeout exports, and map external SSD / Lightroom Classic `.lrcat` paths in `studio.conf`.

**Days 3–5 — Photo & Gallery Indexing:**
Scan EXIF/GPS metadata, build contact sheets, link dates to `my_digital_brain.md`, run quick yes/no face & landmark confirmations, audit Lightroom keywords/faces (`/lr-organize`), and preview album/collection structure. Human narrates ~20%; Antigravity connects the rest.

**Days 5–7 — Social Archives & Camera B-Roll:**
Index Instagram archive chronologically and organize camera B-roll / `.gpx` ride folders with `best_segments` timecodes.

**Day 7 — Working Folders & Format Rules:**
Finalize studio tier directories and capture `RULES.md` / Section 5 Storyboard presets for the creator's 1–2 core video formats.

**Days 8–9 — FilmCraft MCP, Voice & Music Integrations:**
Install **FilmCraft** via ArtCraft Launcher (`check_filmcraft_env.py --sync-cli`), verify `--control 9876` live MCP bridge, connect **Epidemic Sound MCP** (and/or CreatorMix catalog + 209-SFX `catalog.json`), and test Auphonic / Gemini TTS voice pipeline.

**Days 10–14 — First Complete Film:**
Start with a focused `1–5 minute` video:
`Ingest & Storyboard` → `Speech / Rough Cut Review` → `Angles & Ken Burns` → `Motion Blueprint` → `V2 Overlays & V3 Flashbacks` → `A1–A4 Audio Mix, Ducking & Peak-Aligned SFX` → `Fact-Based Verification` → `Human Review Gate` → `4K Export & Thumbnail Options`. Record every single revision note permanently into Personal Rules.

**Ongoing:**
Background archive indexing continues steadily; `/ingest-media` & `/storyboard` keep new shoots indexed automatically; every new film comes together faster and sharper than the last.

---

## 14. Strict Prohibitions

- 🛑 **Never** delete, move, crop in place, or overwrite raw camera files, gallery originals, Lightroom masters, or archive exports.
- 🛑 **Never** render a final deliverable as "complete" or upload/publish to YouTube/Flickr without explicit human approval.
- 🛑 **Never** butcher speech meaning, cut across non-silent word tails/inhales, or apply heavy speech cuts without showing a *"Before / After"* sample first.
- 🛑 **Never** build complex upper-track animations on a talking-head video before the human has approved the underlying speech cut.
- 🛑 **Never** drop vertical `9:16` videos with ugly black/blurred sidebars directly into a horizontal `16:9` frame (use horizontal footage, full-bleed subject-aware framing, or an intentional phone-UI/PiP card).
- 🛑 **Never** use generic stock footage when matching personal footage exists—and never use cheesy stock clips of "smiling office people."
- 🛑 **Never** generate "plastic" AI text-wall pop-ups, redundant icon+transcript cards, or color emojis inside motion graphics.
- 🛑 **Never** cover the speaker's face with an overlay or PiP window; on side angles, never place graphics behind the back of the speaker's head.
- 🛑 **Never** show the current video's talking-head camera inside an animation next to the exact same camera in a corner PiP ("double mirror").
- 🛑 **Never** use unlicensed commercial music or Content ID globally blocked artists on YouTube.
- 🛑 **Never** insert generative AI video/images without explicit human consent.
- 🛑 **Never** print API keys, OAuth tokens, or passwords in chat or commit secrets to Git (use 1Password `envvar:*` / `direnv` or untracked `.env`).
- 🛑 **Never** overwrite an already-imported timeline asset under the exact same filename without versioning (`_v2.mov`) or reloading the FilmCraft project.
- 🛑 **Never** expose private off-limits information on screen, in voice-over, or in metadata (permanent home street names/unit numbers, IDs, private chats, or unconsented individuals).
- 🛑 **Never** touch unrelated clips, tracks, or folders outside the scope of the requested edit.
- 🛑 **Never** say *"Done!"* before inspecting rendered timeline frames and measuring EBU R128 loudness by fact.

---

## 15. Cheat Sheet: What to Say to Antigravity

**Getting Started**
- *"Read `Editing_Constitution_EN.md` in full and guide me."*
- *"What is our next step?"*
- *"I can't find that button"* (+ screenshot or open Chrome tab)

**Digital Brain & Archive Indexing**
- *"`/interview-brain` — let's talk through my life eras; ask me questions."*
- *"Index my photo folder / audit my Lightroom catalog (`/lr-organize`) step by step."*
- *"Here are three photos of my brother—find him across the archive and preview an album."*
- *"Propose an album/collection structure for my gallery—show a dry-run preview first."*
- *"Index my Instagram export archive."*
- *"Organize my camera B-roll clips and log the best action segments."*
- *"`/restore-photos` — restore and colorize these 1980s B&W film scans."*

**Storyboarding & Timeline Editing**
- *"`/storyboard ~/Movies/2026/<project_folder>`"*
- *"`/build-timeline ~/Movies/2026/<project_folder>`"*
- *"Show me the speech-only timeline first, without animations."*
- *"Show me two 1-minute before/after speech trim samples."*
- *"You missed a repeated phrase around minute 4."*
- *"Trim more gently—the sentences feel rushed."*
- *"Drop in my archival clip/photo where I rode this pass two years ago."*
- *"Find photos from the beach trip with my brother."*
- *"Switch to the side B-camera angle here."*
- *"Use the 1.2× punch-in less frequently."*
- *"Keep the screen recording visible here instead of cutting to my face."*
- *"The corner PiP window is covering the chart—hide it during this section."*

**Motion Design & Style**
- *"Design visual inserts for the first three minutes and show me the plan."*
- *"Drop it onto the live FilmCraft timeline so I can watch it play."*
- *"This card feels plastic—match the style of this screenshot (`/`clone-graphic-style`)."*
- *"Show this as a visual process (`before → action → after`), not a text card."*
- *"Mask the keyword behind my shoulders on this chapter opener."*
- *"Put a B-roll clip on V3 above this animation so I can toggle and compare both."*

**Audio, Music & Sound Design**
- *"Run my dialogue through Auphonic on two presets so I can compare."*
- *"`/find-music` — find 4 fresh music candidates (with 10s previews) that we haven't used in past videos."*
- *"`/swap-music` — swap the track on A2."*
- *"The background music is too loud under our conversation."*
- *"Add peak-aligned sound effects from `02_SFX` onto the animations."*

**Polishing, Review & Release**
- *"What quick pickup shots could I film to elevate this edit?"*
- *"Drop timeline markers on every spot you changed."*
- *"Memorize this correction permanently for all future videos."*
- *"Is the timeline ready? Verify frames and loudness and tell me honestly if anything looks off."*
- *"Export the 4K master for YouTube."*
- *"Generate a contact sheet of 20 thumbnail variants."*
- *"`/publish-youtube` / `/publish-flickr` — prepare metadata, chapters, and localized editions."*

---

## 16. Frequently Asked Questions

**Antigravity hits rate limits or context gets long.**
Use `/compact` in long chat threads to free context window cleanly, inspect video via `.proxies/` contact sheets rather than raw multi-GB video files, and make edits on the `.fcproj` timeline rather than full video re-encodes. For heavy daily 4K production, **Google AI Ultra** provides massive continuous frontier headroom.

**FilmCraft (or DaVinci) shows red "Offline Media" clips.**
A referenced source file was moved, renamed, or lives on an unmounted external SSD (`/Volumes/Crucial-4T`). Mount the drive or run `/relink-archive` (`relink_project_media.py`) to update paths across `.fcproj` and `project_manifest.json` in milliseconds.

**Replaced an overlay or audio file on disk, but the NLE still plays the old version.**
File-path media caching. Always save revised renders with an incremented version suffix (`_v2.mov`, `_v3.wav`) and reload the `.fcproj` via `file.open` over the FilmCraft MCP bridge.

**Rendered export came out with audio only (black/missing video).**
Run a 120-frame midpoint test first, export explicit frame ranges with `check_filmcraft_env.py` verifying `FilmCraft.app` == `filmcraft-cli` version, and verify output file size (`~250–350 MB/min` for 4K) + `ffprobe` streams immediately after export.

**Audio and video lip-sync drifted apart.**
Wireless lavaliers can lag by `20–60 ms` (nudge audio offset to match lip plosives), or variable-frame-rate smartphone clips drifted against constant-frame-rate timelines (conform to constant timeline frame rate matching the primary camera). For BleeqUP POV glasses with standby RTC clock drift, `ranger-sync` automatically realigns timestamps against iPhone/GPX references.

**YouTube flagged or blocked the background music.**
Either your YouTube channel isn't linked inside your Epidemic Sound account settings, or a personal playlist song belongs to a Content ID globally blocking artist (e.g., AC/DC, Eagles, Led Zeppelin). Link your channel in Epidemic Sound or run `/find-music` (`agvs_core.epidemic_sound --similar`) to swap in an acoustically matched, copyright-cleared track in `0.4s` via `/swap-music`.

**Timestamps in the YouTube description didn't turn into clickable chapters.**
Check the four YouTube rules: first chapter must be `0:00` (`00:00`), minimum 3 chapters in ascending order, every chapter ≥ 10 seconds long. Re-save the description in YouTube Studio if needed.

**YouTube Closed Captions (`CC`) aren't displaying on my desktop browser right after heavy testing.**
Rapid automated `yt-dlp` or `timedtext` scraping can trigger a temporary `30–60 min` HTTP 429 IP cooldown on `youtube.com/api/timedtext` (verify on a phone over cellular data—the uploaded `.srt` tracks are completely intact!). Our SHA-256 caption hash cache avoids redundant caption API calls.

**Instagram hasn't emailed the archive download link yet.**
Check Spam/Promotions folders; multi-year High-Quality JSON archives can take `24–72 hours` to package and arrive split across multiple ZIP download links.

**Running low on internal Mac SSD space.**
Use the 3-tier `studio.conf` split: keep lightweight `.fcproj` timelines and catalogs in your studio repo, move completed raw ride/shoot folders from `~/Movies/YEAR/` to your external NVMe SSD (`/Volumes/Crucial-4T/Movies/YEAR/`) and run `/relink-archive`, and let `export_cleanup` auto-delete verified dual-published `.mp4` exports from `~/Movies/Exports/`.

**Antigravity picked the wrong archival clip.**
Tell it which shot to use instead and ask it to flag the bad clip `"do_not_use": true` in the archive index so it is never selected again.

**I want my edits or graphics to match a specific creator's look.**
Share 2–3 reference YouTube links + timestamps (or screenshots). Run `/clone-graphic-style` to extract exact color, typography, and motion tokens into `03_Style_Presets/` and codify their pacing rules into your format preset.

---

# Appendices

## A1. End-to-End Case Study Breakdown: *"AI Video Editing from Zero to PRO"*

This is the real-world production post-mortem of Igor Brekhov's 45-minute flagship video ([watch on YouTube](https://www.youtube.com/watch?v=l30VMUhaff0)) edited using this Constitution—documenting what happened at every stage and every mistake the AI made before human corrections turned into the permanent rules above. Study this so you never repeat those mistakes on a new project.

**Raw Source Material:** A 51-minute recorded livestream consisting of four separate files: Primary close-up camera, Side wide B-camera, 4K screen recording showing the NLE/gallery/files, and an isolated microphone stem—walking through an 11-step mind-map.

1. **Voice Cleanup & Sync:** Dialogue stem cleaned in Auphonic. Every camera and screen recording frame-synced to the master broadcast mix via audio waveform correlation. Corner speaker PiP frame-locked to the screen recording.
2. **Speech Pass #1 — Failure (Too Aggressive):** The AI initially cut speech "by semantic summary" (stripping repeats, false starts, and paraphrased explanations) and crushed pauses down to `0.12 s`—slashing 50 minutes down to 37 minutes—and immediately laid all animations on top.
   - *Human feedback:* *"Way too aggressive—you butchered it! Every sentence feels chopped and breathless. You should have gently trimmed only 'uhms' first, shown me the speech-only timeline, and only added animations after I approved the speech."*
   - → **Born Rule:** Gentle first pass + mandatory speech-only timeline review gate before building upper visual layers (6.4, 8.1).
3. **Speech Pass #2 — Gentle & Collaborative:** Removed only isolated `"uh"` / `"um"` vocalizations inside clean silence valleys, shortened long pauses to `0.2–0.3 s`, and preserved natural inhales (`50.6 min → 48.5 min`). The human trimmed the opening manually and noted: *"Find the stutters/repeats—you missed many."*
   - Standard Whisper had silently smoothed over repeated words! Running **verbatim acoustic forced alignment** uncovered 29 exact stutters. The human trimmed a few more connectors (*"so yeah"* + pause, false starts) and said: *"Learn from my cuts and trim smarter."*
   - Studying those human edit points uncovered 144 matching spots across the film; the human tweaked the final 7 and locked the speech master at **45 minutes**.
   - → **Born Rules:** Verbatim word alignment for intra-phrase cuts + learning from the human's manual trims (8.1, A4.1).
4. **Animations on Locked Speech:** 190 custom 4K HTML/ProRes scenes + 11 chapter titles. Wherever speech had been trimmed inside a scene's span, the animation was trimmed at its nearest static hold frames so motion never jumped (9.6).
5. **Corner Speaker PiP Window:** Initially, full-screen animations ran back-to-back for over a minute, making the speaker disappear completely.
   - *Human feedback:* *"When full-screen graphics run long (>15s), show my rounded camera window on the bottom right. When short (10–15s), leave it off."*
   - Next pass: the PiP covered folders and text in the corner (*"My PiP is blocking important UI here—hide it"*). Auditing all 59 PiP placements and hiding the PiP whenever the bottom-right quadrant contained active UI fixed every collision.
   - → **Born Rules:** Section 9.4.
6. **Livestream Screen Recording Logic:** The AI initially cut away from the screen recording whenever pixels were static.
   - *Human feedback:* *"I'm explaining a timeline track in the NLE and you hid the screen! Conversely, when the static mind-map diagram is just sitting there, cut to my face—and never flash the screen for half a second."*
   - → **Born Rules:** Static mind-maps/slides → show speaker's face; active software UI being discussed → keep screen visible even if mouse pauses; any cut `< 1.5 s` is an editing defect (8.3).
7. **Camera Angles & Headroom:** *"Use the 1.2× punch-in less often, and give me headroom—my hair is getting clipped. Also weave in the side B-camera occasionally."*
   - → **Born Rules:** `1.2×` punch-in ≤ 25% of runtime with downward Y-shift for headroom + periodic side-angle breathers (8.2).
8. **The Opening Hook:** First draft recycled raw livestream overlay fragments and showed the speaker's webcam inside an NLE window right next to his identical PiP (*"Two duplicate screens of me—looks cheap"*).
   - *Rebuilt Hook:* Subtle `+3%` push-in on Primary camera → sleek full-screen 4K visual montage of real camera footage (*"what complex editing looks like"*) → `2 seconds` on Side B-camera → brisk chapter animations (no redundant PiP needed on short openers).
   - → **Born Rules:** Section 9.4.
9. **Side Angle + Gaze Placement:** *"Put overlays in front of my face where I'm looking—never behind the back of my head! That's the entire reason I framed the side camera off-center. And alternate: Primary + graphic → Side angle + graphic."*
   - → **Born Rules:** Section 9.3.
10. **Personal B-Roll Over Stock:** One scene used generic stock highway footage and the creator's oldest motorcycle clip. *"Why use stock when my B-roll library is full of gorgeous 4K shots? Pick fresher horizontal clips!"* Swapped in crisp horizontal studio, night motorcycle highway, sunset, and helicopter clips.
    - → **Born Rules:** Sections 8.4, 8.5, 9.2.
11. **Native Product Mention:** Concise custom motion callout at minute 7 matching spoken mention of the creator's community.
12. **Broadcast Audio & 683 Peak-Aligned SFX:** Auphonic voice stem; subtle chapter-specific ambient beds `-20 dB` under voice; **683 motion-synced sound effects** aligned to animation velocity peaks; final master measured at **`-13.7 LUFS`**.
13. **Color-Coded Revision Markers:** Every revised cut flagged with a marker so review took minutes instead of 45 minutes.
14. **Render Bug & Cure:** 120-frame test passed, yet two full-timeline NLE exports wrote audio-only containers before switching to explicit start-to-end frame-range rendering with a file-size watchdog (`4K, 40 Mbps, 45 min = 12 GB`).
15. **Thumbnails:** First 3 attempts looked low-res; next 50 used glossy 3D text over heavy background blur (*"Cheap AI look—blur is awful"*). Switching to **Apple-clean minimalism**—authentic sharp studio frame, crisp bold typography, subtle localized dark gradient solely under the text—nailed it; generated 100+ layout variants across two camera angles and selected the top 3 for YouTube A/B testing (12.2).
16. **Headless API Upload:** Uploaded as `Private`, populated title, description, 14 timeline-exact `0:00` chapters, thumbnail, verified 4K processing and chapter scrub-bar markers, then published on human command.

**Takeaway:** World-class AI editing is a sharp creative dialogue across focused iterations—and because every correction is codified into your Constitution, every subsequent film starts where the last one finished.

---

## A2. Format Rules — Ready-to-Use Starter Templates

Offer these starter presets when configuring a new format (`RULES.md` or `Storyboard.md` Section 5 knobs); the creator customizes them by voice.

### 1. YouTube — Long-Form Horizontal (Tutorial, Breakdown, Story)
- **Canvas:** `3840×2160` (`16:9`), native camera frame rate (`23.976` / `25` / `29.97` / `30` fps).
- **Opening Hook (`0–5 s`):** Immediate outcome or strongest statement + subtle `+3%` push-in + brisk visual teaser montage; zero drawn-out greetings.
- **Speech:** Gentle cleanup (8.1), `0.2–0.3 s` natural breath pauses.
- **Angles:** Primary wide anchor; `1.2×` headroom-shifted punch-in ~25% of runtime (`3–12 s` holds, max once per `15 s`); Side B-cam every `60–120 s` (`3–10 s` holds).
- **Motion Design:** Visual insert every `8–15 s`; varied formats; speaker on screen ≥ 40%; corner PiP over full-screen graphics `> 15 s`.
- **Chapters:** `2–3 s` chapter title cards + matching `00:00` YouTube description timestamps.
- **B-Roll:** Literal semantic match only, `3–6 s`, aligned to cuts or ≥ 3 s clearance.
- **Music & SFX:** Subtle bed `-20 dB` below voice (one track per chapter) + `peak_ms`-aligned SFX on all visible animations.
- **Subtitles:** Clean unburned 4K video (`burnCaptions: false`) + uploaded `.srt` CC tracks (`EN`/`UA`/`RU`).
- **Export:** H.264 / HEVC, `35–45 Mbps`, `-14 LUFS` / ≤ −1 dBFS.

### 2. Reels / Shorts / TikTok — Vertical (`9:16`)
- **Canvas:** `1080×1920` or `2160×3840` (`9:16`).
- **Hook (`0–2 s`):** Strongest visual or surprising statement on Frame 1—zero title intros.
- **Speech:** Tighter cadence (`0.1–0.2 s` pauses) without clipping consonant tails.
- **Visual Cadence:** Cut/change every `1–3 seconds` (angle, punch-in, B-roll, graphic).
- **Burned-In Captions:** Bold `2–4 words` in center-chest safe zone (never bottom 20% or right-edge icon column).
- **Graphics:** Bold, phone-legible scale, redrawn natively for `9:16` (never letterboxed `16:9` scenes).
- **Music:** Rhythmic bed tucked cleanly under voice (or beat-synced cuts when voiceless).
- **Ending:** Seamless loop back into Frame 1 or 1-sentence CTA.
- **Export:** H.264, `15–25 Mbps`.

### 3. Lesson / Structured Course Module
- Clarity trumps flashy pacing.
- Animations demonstrate concrete interfaces, workflows, and `Before → After` transformations; glass cards strictly for real step lists.
- Screen recordings visible whenever discussing software UI (with synced PiP); cut to full-screen instructor during conceptual explanations over static diagrams.
- Ultra-quiet ambient music (`-24 to -30 dB` below voice) or pure Studio-Dry voice.

### 4. Cycling, Travel & Lifestyle Vlog (AGVS Signature Format)
- Story arc, human camaraderie, place lore, and musical atmosphere lead.
- Multi-camera synced POV (`DJI Osmo Action 5 Pro` 4K forward hero + `BleeqUP Rover` head-turn landmarks + `iPhone 15 Pro` portraits) + Lightroom `.lrcat` GPS flashbacks + full-bleed subject-aware Ken Burns stills.
- Signature AGVS opening/closing Postcard Bookends (`agvs_bookends`;workout metrics omitted on non-workout films).
- Scene-matched licensed music (`Epidemic Sound MCP` / curated library) swells to `-15.5..-18 dB` on pure riding/scenic vistas and ducks smoothly (`6.5–14 dB`) under live dialogue (`A1`) and Studio-Dry voice-over (`A4`).
- Clean 4K frame (`burnCaptions: false`) + localized `EN`/`UA`/`RU` editions & `.srt` captions.

### 5. Livestream Replay
- Frame-sync all isolated camera, mic, and screen stems to the broadcast reference.
- Cut pre-show countdowns, *"can you hear me?"* mic checks, dead tech pauses, and off-topic chat tangents.
- Screen visible for live software demos; speaker full-screen over idle slides/maps; synced corner PiP.

### 6. Workout / Yoga / Mobility Follow-Along
- Full-body wide framing—never crop off hands or feet during exercises!
- Clean, high-contrast exercise name + rep counter / countdown timer.
- Pull archival *"Before"* flexibility/form clips from the library whenever the coach references past progress.
- Upbeat rhythmic music ducked cleanly beneath coaching cues.

### 7. Podcast / Two-Person Interview
- Cut cleanly to the active speaker with natural `2–4 s` listener reaction cutaways (nods, laughter).
- Preserve conversational overlap, warmth, and shared laughter—never over-sanitize dialogue rhythm.
- Occasional visual insert (`V2`/`V3`) when discussing a specific photo, article, or trip; clear thematic chapters.

---

## A3. Motion Design Pattern Library — 28 Proven Recipes

Use these battle-tested visual patterns instead of generic text boxes—always picking the recipe that **visually demonstrates the spoken object** and alternating formats (`24–30 fps`).

### Full-Screen Interface & Process Scenes (`V1`/`V2` Opaque)
1. **Gallery Cleanup (`6–12 s`):** Real photo grid of the creator's shots + red storage meter (`2.0 TB`). Duplicates, screenshots, and blurry shots fly into the trash across three passes as the meter drops and turns green (`100 GB`). *Cues: decluttering, storage, organizing.*
2. **Chaos to Albums (`5–10 s`):** Scattered pile of hundreds of thumbnails smoothly sorts itself into labeled album covers (*Cycling, Family, Travel, Archive*) snapping into a clean grid. *Cues: structuring an archive, Lightroom organization.*
3. **Instant Semantic Search (`5–8 s`):** Search bar types `"coastal sunset"`—first showing `"0 results"` (before indexing), then lighting up with matching personal clips in a crisp grid (after indexing). *Cues: AI finding personal footage.*
4. **AI Indexing Card (`4–6 s`):** Creator's frame on the left; structured metadata card typing line-by-line on the right (`What: Climbing Coll de Femenia · Where: Mallorca · When: Nov 2026`). *Cues: how media indexing works.*
5. **Face Discovery in a Crowd (`5–7 s`):** 3 reference portraits on left → scanning highlight sweeps across an archive grid and locks a clean focus frame onto that person in the background of a group photo. *Cues: finding family/friends across decades.*
6. **Timeline Self-Assembly (`5–8 s`):** Blank FilmCraft timeline at `00:00` → tracks (`V1 Video`, `V2 Motion`, `V3 B-Roll`, `A1 Voice`, `A2 Music`, `A3 SFX`) populate clip-by-clip in rapid choreography. *Cues: automated timeline assembly.*
7. **3D Timeline Layer Explode (`4–6 s`):** Dense multi-track edit tilts into isometric 3D space, separating video, overlay, music, and SFX strata. *Cues: anatomy of a complex edit.*
8. **Before / After Wipe (`4–6 s`):** Split-screen vertical wipe sweeps from flat raw talking-head (`Before`) to graded, motion-scored cut (`After`). *Cues: transformation, color/ restoration.*
9. **Antigravity Chat Execution (`5–8 s`):** User prompt *"Edit this ride folder"* → clean checklist ticks off live (`Speech trimmed · Flashbacks matched · Overlays rendered · 4-track mix calibrated`). *Cues: chat-driven workflow.*
10. **Self-Building Folders (`4–6 s`):** macOS Finder window where `01_Sources`, `03_Audio_Library`, `04_Project_Catalog`, and `Exports` materialize cleanly in hierarchy. *Cues: workspace setup.*
11. **Living Constitution Document (`4–6 s`):** Clean dark editor scrolling key laws while `"Read Editing_Constitution_EN.md and guide me"` types and sends below. *Cues: one file driving the workflow.*
12. **Two-Week Roadmap Calendar (`4–6 s`):** Monthly grid highlighting *Indexing*, *First Film*, and *Weekly Sync* milestones. *Cues: timeline, consistency.*
13. **Cost/Authenticity Scale (`3–5 s`):** Minimal balance scale comparing *"Synthetic AI Slop"* (heavy coin stack) vs. *"Your Real Footage"* (camera icon)—tipping decisively toward real footage. *Cues: why authentic media wins.*

### Social & Mobile Mockups (Smartphone Bezel)
14. **Story Carousel (`4–8 s`):** Phone bezel with segmented top progress bars advancing every `~0.9 s` through real archived Stories. *Cues: daily Stories, past eras.*
15. **Live Instagram / YouTube Profile (`3–6 s`):** Creator's real avatar, stats, and scrolling post grid. *Cues: channel growth, portfolio.*
16. **Reel View Counter (`3–5 s`):** Vertical clip playing inside phone frame while view counter rolls upward smoothly. *Cues: reach, retention.*
17. **Incoming Audience DMs (`3–5 s`):** Clean notification banners cascading down (*"How did you edit this?"*, *"Send the guide!"*). *Cues: viewer feedback.*
18. **Instagram Archive Unpack (`5–8 s`):** *"Your export is ready"* email → ZIP unfolds into chronological year stacks (`2014 → Today`). *Cues: downloading social history.*

### Transparent In-Frame Overlays Beside the Speaker (`V2` ProRes 4444 Alpha)
19. **Wall-Tracked Typography (`2–4 s`):** 1–3 crisp words composited directly onto the studio wall space; key word gets struck through or drops out of frame. *Cues: sharp contrast point.*
20. **Giant Masked Word Behind Head (`2–4 s`):** Bold single thesis word rises behind the rotoscoped speaker (`max 1 per chapter`). *Cues: chapter thesis.*
21. **Frosted Glass Checklist:** Semi-transparent card where genuine step items check off on the exact spoken beats. *Cues: true lists/requirements.*
22. **Floating Live B-Roll Card (`3–5 s`):** Clean rounded borderless panel playing a personal clip beside the speaker (zero redundant caption). *Cues: brief personal proof.*
23. **Life Triptych (`3–6 s`):** Three aligned panels playing three distinct hobbies/scenes simultaneously. *Cues: multi-faceted biography.*
24. **Kinetic Metric Callout (`2–3 s`):** Verified bold number + 1-word unit sliding in from frame edge (or animated climb/stat HUD gauge). *Cues: real distance, elevation, hours.*
25. **Toolchain Node Row (`3–4 s`):** Vector app icons (`Antigravity` → `FilmCraft` → `YouTube`) appearing in sequence connected by a fine vector line. *Cues: pipeline overview.*

### Titles, Maps & Transitions
26. **Chapter Opener (`2–3 s`):** Step number + concise title sliding in with a thin overall film progress bar.
27. **Film Roadmap (`5–8 s`):** Full chapter outline highlighting the active section during the intro.
28. **Cold-Open Montage Grid (`8–12 s`) / GPX Route Postcard (`3.5 s`):** Rapid multi-panel showcase of the creator's sharpest real-world shots—or tilted postcard over an animated GPX route map.

### Craft Details That Separate Broadcast Design From Amateur Templates
- Elements **enter from and exit cleanly beyond the frame edges** rather than fading in/out in place.
- Smooth **`ease-out` landings** without cheesy rubbery bounce (unless explicitly playful).
- **Subframe motion blur** on fast slides/whips.
- **One accent color** + generous **30–40% negative space ("breathing room")**.
- **Consistent grid geometry:** identical corner radii, padding, and gap spacing across sibling panels.
- **100% authentic creator content** inside every frame—zero fake placeholders.
- **Word-locked choreography** that exits promptly the moment the thought finishes.

---

## A4. Technical Reference for Antigravity

### A4.1. Surgical Speech Cleanup Pipeline
1. **Extract Reference Voice Stem:** `48 kHz` mono WAV from primary mic (or Auphonic-cleaned master).
2. **Initial Transcription:** Run `whisper-cli` (`large-v3` / `large-v3-turbo` on Apple Silicon Metal) with word timestamps.
3. **Verbatim Forced Alignment:** Because standard Whisper drops stutters and repeats, run character/phoneme forced alignment (`wav2vec2` or acoustic DTW alignment) whenever cutting mid-sentence so every repeated syllable has millisecond-accurate `[start_s, end_s]` bounds.
4. **Filler Detection (`"uh"`, `"um"`):** Combine transcript tokens with sustained flat-pitch vowel energy islands (`0.2–1.0 s`) surrounded by silence (or import Auphonic's filler-cut markers).
5. **Silence & Breath Shaping:**
   - Silence threshold: `~ -40 dB` relative to voice peak.
   - Non-breath silence `> 0.35 s` → trim down to **`0.20 s`**.
   - Breath pause (inhale energy `~ -31 dB`) `> 0.60 s` → trim pre-breath dead air down to **`0.30 s` total while keeping the inhale intact**.
6. **Zero-Crossing / Valley Cut Point:** Locate the minimum RMS energy window (`100–150 ms`) immediately before the next word's onset—never slice across active phoneme energy.
7. **Micro-Crossfades:** Apply `5–10 ms` audio crossfades at every splice so zero clicks occur.
8. **Time-Warp Cut Map (`before_s -> after_s`):** Persist the piecewise time-mapping JSON so any markers, multi-cam angles, or B-roll cues map deterministically onto the trimmed timeline.
9. **Marker Review:** Flag every trim on the timeline with its reason (`"repeat"`, `"uhm"`, `"pause"`); clear markers once approved.

### A4.2. Motion-Velocity Peak Sound Sync (`peak_ms`)
1. Render the `V2` animation clip.
2. Compute frame-to-frame optical displacement / alpha-masked pixel delta across consecutive frames (`n - 1` → `n`) at downsampled proxy resolution to locate exact **velocity peak frames** (`t_visual_peak_s`).
3. Select the matching role sound from `03_Audio_Library/02_SFX/catalog.json` (which stores pre-measured `peak_ms`) and place the audio clip on `A3` at:
   $$\text{clip\_start\_s} = t_{\text{visual\_peak\_s}} - \frac{\text{peak\_ms}}{1000.0}$$
   (verified within ± 8 frames of the scene event).
4. Scale SFX category (`soft` / `medium` / `heavy` layered whoosh or `tick`) strictly by peak motion magnitude, and audit that zero large visible animations were left silent.

### A4.3. Deterministic 4K HTML Animation Scene Skeleton
```html
<!doctype html>
<html><head><meta charset="utf-8">
<style>
  /* Load local studio fonts via @font-face — never rely on slow CDN flashes */
  body { margin: 0; width: 3840px; height: 2160px; overflow: hidden; background: transparent; }
</style></head>
<body>
<div id="scene"></div>
<script>
  const FPS = 30000 / 1001;                  // Match exact sequence FPS (e.g. 29.97, 30, or 24000/1001)
  const easeOut = t => 1 - Math.pow(1 - t, 3);
  const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
  const frameToSec = f => f / FPS;

  // Deterministic frame renderer for timestamp t (in seconds)
  // Example: slide element in starting on word frame 36 over 14 frames
  window.render = async (t) => {
    const p = easeOut(clamp((t - frameToSec(36)) / frameToSec(14)));
    document.getElementById('scene').style.transform = `translateX(${(1 - p) * 1200}px)`;
  };
  window.ready = () => document.fonts.ready;
</script></body></html>
```
**Render loop:** Wait for `window.ready()`, step `n = 0 .. total_frames - 1` calling `window.render(n / FPS)` (averaging `8–16` subframes when motion blur is enabled), capture transparent PNG frames via headless Chrome/Playwright, and encode to **ProRes 4444** (`ffmpeg -framerate 30 -i frame_%05d.png -c:v prores_ks -profile:v 4444 -pix_fmt yuva444p10le overlay.mov`) or **ProRes 422 HQ** for opaque full-screen scenes.

### A4.4. Essential `ffmpeg` & `ffprobe` One-Liners
- **Extract 48 kHz mono dialogue WAV:**
  `ffmpeg -i in.mov -vn -ac 1 -ar 48000 voice.wav`
- **Extract single 4K frame at `12.5s`:**
  `ffmpeg -ss 12.5 -i in.mov -frames:v 1 frame.jpg`
- **Build `6×6` thumbnail contact sheet (1 frame every 10s):**
  `ffmpeg -i in.mov -vf "fps=1/10,scale=320:-1,tile=6x6" sheet.jpg`
- **Apply 3D `.cube` LUT to Log B-roll:**
  `ffmpeg -i in.mp4 -vf "lut3d=camera_rec709.cube" -c:v prores_ks -profile:v 3 out.mov`
- **Measure EBU R128 Integrated Loudness (`I`) & True Peak (`Peak`):**
  `ffmpeg -i final.mp4 -af ebur128=peak=true -f null -`
- **Inspect stream codecs, resolution, frame rate & duration (JSON):**
  `ffprobe -v error -show_entries stream=codec_name,width,height,r_frame_rate:format=duration,size -of json final.mp4`

### A4.5. Editing Multi-Stem Livestream Recordings (OBS / Riverside / Ecamm)
- Sync isolated camera ISO files, screen capture, and dedicated mic stem against the reference program mix via audio cross-correlation (verifying frame-accurate lip & hand-gesture lock).
- Track layout: `V1` alternates full-screen speaker cameras and full-screen software demos; dedicated PiP lane places the synced corner webcam over long screen demos.
- Strip pre-stream waiting screens, *"can everyone hear me?"* checks, long app loading spinners, and off-topic chat reading; then edit like a high-craft tutorial.

### A4.6. Selecting Expressive Frames for Thumbnails
- Sample primary camera frames every `5–10 seconds` (preferring natural speech pauses where the mouth isn't twisted mid-consonant!).
- Filter for sharp eyes, calm confident expression or genuine smile, upright posture, and zero hand motion-blur.
- Present a contact sheet of the `20–30` strongest expressions for the human to pick `3–5`, optionally applying foreground person segmentation so bold headline typography tucks cleanly behind their shoulder/head.

---

## A5. Example of the First Onboarding Conversation

How your very first reply should read when a new creator says *"Read `Editing_Constitution_EN.md` and guide me"*:

> Read in full. Together we'll set up your studio so I can edit your films like a seasoned creative director—complete with personal flashbacks from your real life, clean speech cuts, motion design, and broadcast sound. First, let's get acquainted—reply briefly (voice dictation is great):
> 1. Mac or Windows, and how much free disk space (plus any external SSD)?
> 2. What video formats do you make, and which one is your top priority right now?
> 3. What cameras and microphones do you shoot with?
> 4. Do you already have **FilmCraft** (ArtCraft) or DaVinci Resolve installed?
> 5. What is your channel about and who watches it?
> 6. Roughly how much photo/video archive do you have (Photos / Lightroom / action-cam B-roll / Instagram)?
> 7. Where would you like your studio folders and hot media (`~/Movies/`) to live?
> 8. Which subscriptions/tools do you already use (Google AI plan, Epidemic Sound, Auphonic, 1Password)?
> 9. Share 1–2 videos whose editing style you love.
> 10. Who or what must **never** appear on screen?

Once they answer, reply with a clear, concrete action plan:

> Here is your tailored studio plan:
> 1. **Tonight (30 min):** I'll verify/install `ffmpeg` & `whisper.cpp`, create your workspace folders, `GEMINI.md`, and Digital Brain files automatically—nothing needed from you.
> 2. **Tomorrow (1–2 hrs):** We'll run a relaxed `/interview-brain` voice chat about your life eras and channel lore.
> 3. **Instagram archive request (5 min):** I'll walk you through requesting your JSON archive (arrives in 24–48h).
> 4. **Photo & B-roll archive:** We'll point `studio.conf` at your external SSD / Lightroom catalog and index it in batches over 3 days.
> 5. **FilmCraft live MCP bridge:** We'll install FilmCraft via ArtCraft Launcher right before our first cut.
> 6. **First film:** Your 3-minute video from `~/Movies/...`.
> Ready for me to start Step 1?

And when guiding through an external service setup, go one bite-sized step at a time:

> **Step 1 of 3 — Epidemic Sound (for licensed music & sound effects).**
> Open https://www.epidemicsound.com, sign in, and link your YouTube channel under *Account → Channels* so uploads never get copyright claims. Reply **"done"** once linked (or send a screenshot if the menu moved).

> Done? Great—now generate your developer/MCP key, save it to 1Password as `envvar:EPIDEMIC_SOUND_MCP_API_KEY` (or your `.env` file), and let me know so I can test the connection.

> Verified! Epidemic Sound MCP responded cleanly. Next up: voice processing.

---

## A6. Question Bank for the Digital Brain (`/interview-brain`)

Ask **3–5 questions at a time**, grouped naturally by era across sessions, writing answers immediately into `my_digital_brain.md`:

**Childhood & Education**
1. Where and in what year were you born?
2. Which towns or cities did you grow up in? Did your family move?
3. Where did you study—high school, university, graduate programs, courses—and during which years?
4. What were your biggest passions in childhood and university?
5. Do you have scanned film photos or home videos from childhood/university, and where are they stored?

**Career & Work Eras**
6. Walk me through your career chronologically starting from your very first job.
7. What did you actually build or do in each role, and what moments stand out most?
8. Why and when did you transition between roles or companies?
9. Do photos or videos exist from those workplaces, teams, or trips?
10. Which projects or milestones are you proudest of?

**Channel, Craft & Creative Mission**
11. When and why did you start filming or publishing videos?
12. What were your earliest uploads like—do you still have them?
13. Which video resonated most so far, and why do you think it worked?
14. What recurring themes or stories show up across your videos?
15. Who is watching (primary geography, languages, fellow enthusiasts, family/friends)?
16. Are you building any open-source projects, clubs, courses, or products alongside the channel?

**Hobbies, Sports & Gear**
17. Which sports or physical disciplines have been part of your life, and in which years?
18. Music, photography, darkroom film, dance, or other creative crafts?
19. Current camera, lens, action-cam, POV glasses, GPS computer, and microphone rig?
20. Bikes, motorcycles, or vehicles—models, years, and stories behind them?
21. Most memorable trips, mountain passes, or annual travel bases?

**Key People**
22. Who are the most important people in your life (partner/spouse, family, lifelong friends)? Names & how to recognize them?
23. Who is happy to appear on camera—and who prefers **never** to be shown?
24. Regular riding/travel companions who appear frequently in group shots?
25. Creative or work collaborators?

**Places & Privacy**
26. Where do you live now (general area vs. exact street—remembering strict home-address privacy!), and where do you usually film?
27. Favorite local roads, trails, overlooks, or cafés?
28. Recurrent vacation hubs or studios?

**Turning Points**
29. What major turning points reshaped your life, and when?
30. Tough setbacks, injuries, or comeback arcs (if you ever reference them in stories)?
31. Personal achievements that mean the most to you?
32. What do you want your channel and archive to look like 1 to 5 years from now?

**Editing Taste Calibration**
33. Which personal anecdotes do you find yourself telling most often—and where do matching photos live?
34. Which creators or specific videos have editing, pacing, or graphics you admire—and why?
35. What editing clichés annoy you immediately when watching YouTube?
36. What verbal filler habits do you catch yourself saying?
37. Which camera angles, focal lengths, or lighting setups do you feel look best on you?

---

## A7. Shooting for the Edit: Cameras, Settings, Lighting, and Sound

Great editing starts in camera. Share concise, practical shooting tips matched to the creator's setup:

### A7.1. Camera Angles & Mounts
- **Single Studio Camera / Smartphone:** Frame chest-up or waist-up with eyes near the upper third line and clean headroom above hair. Shoot **4K (`3840×2160`)** so `1.2×` timeline punch-ins remain razor-sharp.
- **Two-Camera Studio Setup:** A-Cam straight ahead; **B-Cam offset `30–45°` to the side** framing the speaker on one third with generous negative space *in front of their gaze* dedicated to `V2` motion overlays.
- **Three-Camera Action / Cycling Setup (AGVS Rig):**
  1. Forward Hero 4K stabilized camera (**DJI Osmo Action 5 Pro**, `4K 30fps` `10-bit BT.709`, `Standard` FOV, `RockSteady` on out-front mount) for smooth descents and road vistas;
  2. Eye-level POV camera (**BleeqUP Rover** glasses) for natural head-turn landmark glances and mid-ride `IMG_*.JPG` snapshots;
  3. Smartphone (**iPhone 15 Pro**) for crisp stopped portraits, café scenes, and macro close-ups.
- Lock studio tripods solidly so foreground rotoscope masks align cleanly; match frame rates (`30` / `29.97` or `23.976` / `25` fps) and white balance across all cameras.

### A7.2. Camera & iPhone Settings
- **Resolution:** `4K (3840×2160)` everywhere.
- **Frame Rate:** Pick **one** house standard (`30 / 29.97 fps` for outdoor action/social + US Mac pipelines, or `24 / 25 fps` for studio cinema) and keep all cameras consistent.
- **iPhone Tips:** *Settings → Camera → Record Video → 4K at 30 fps* (or 24 fps). Turn **HDR Video OFF** if delivering standard Rec.709 SDR projects (or ensure automatic HDR-to-SDR tone-mapping on ingest so highlights never blow out pale on SDR monitors!). Long-press the screen in studio setups to lock `AE/AF` on your face.
- **Shutter Speed:** Double the frame rate (`1/60s` at `30fps`, `1/50s` at `25fps`) for natural motion cadence when indoors/using ND filters.

### A7.3. Studio Lighting
- **Key Light:** Large diffused source (softbox or north window) `30–45°` off-axis, slightly above eye level.
- **Fill:** Softer bounce opposite the key to keep shadow detail natural.
- **Rim / Hair Light:** Subtle warm backlight separating shoulders from the room background.
- **Depth in Background:** Bookshelves, practical warm lamp, subtle plants—infinitely richer than sitting 20 cm in front of a flat white drywall. Confirm zero `50/60 Hz` LED flicker at your shutter speed.

### A7.4. Field & Studio Sound
- Wireless chest lavalier (`DJI Mic Mini` / `Mic 2`, `Hollyland`, `Røde`) or overhead boom shotgun.
- Outdoors: disable overly aggressive firmware wind-cancellation that turns human speech robotic/muffled; rely on furry windscreens + post `120–180 Hz` high-pass DSP.
- Always record a **10-second test clip** and listen back on headphones/speakers before a long studio session.

---

## A8. B-Roll Library: What to Shoot Ahead of Time & Ideas by Niche

Encourage the creator to capture `10–20 second` horizontal 4K "evergreen life clips" whenever lighting looks great (hold steady for at least 5 seconds per angle, zero talking needed):

- **Work & Creative Process:** Hands on keyboard close-up; screen showing active timeline/code (zero sensitive data); sketching in a notebook; turning on studio lights; mounting a camera or bike computer.
- **Morning & Everyday Rituals:** Pouring espresso by a sunlit window; opening blinds; prepping ride nutrition; stepping out the door.
- **Road, Trail & City:** Walking/riding away from camera; cockpit POV rolling into a town square; golden-hour ridge silhouettes; wet evening pavement reflections.
- **Hobbies & Craft:** Pre-ride bike check, darkroom/photo print inspection, workout warm-up, *"Before & After"* milestones.
- **Human Moments (With Consent):** Laughing over post-ride coffee, clinking glasses, high-fives at a summit, bustling market stalls.
- **Macro Details:** Spinning freehub, worn musette bag, café pastry, sunlight across desk gear.

### A8.1. Tailored B-Roll & Motion Ideas by Creator Niche
- **Cycling, Endurance & Fitness:** *B-roll:* rolling peloton, climb switchbacks, Garmin mount, espresso stop, recovery stretch. *Motion:* animated GPX climb profile, corner route progress map, heart-rate/grade gauge (translating cryptic physiological stats into human feelings!).
- **Travel & Architecture:** *B-roll:* street textures, mid-century rooflines, local markets, train/plane windows, golden hour. *Motion:* animated route postcard bookends, archival *"Then vs. Now"* photo dissolves, clean date/locality badges.
- **Photography & Video Craft:** *B-roll:* camera in hands, framing through EVF, Lightroom comparison screen, lens swap. *Motion:* focal-length/exposure callouts, side-by-side raw vs. restored B&W-to-color memory dissolves (`/restore-photos`).
- **AI, Coding & Tech Tutorials:** *B-roll:* clean desk shots, multi-monitor workflow, hardware close-ups. *Motion:* prompt → output UI animations, self-assembling timelines, architecture node flows.
- **Cooking / Culinary:** *B-roll:* knife prep macro, rising steam, plating, first bite. *Motion:* frosted-glass ingredient list, temperature/timer badge.
- **Business & Consulting:** *B-roll:* whiteboard sessions, live stage talks, notebook planning. *Motion:* verified metric charts, `Before → Action → After` client workflow diagrams.

---

## A9. How the Human Should Give Revision Notes

Coach the creator on effortless revision shorthand:
- **Cite exact timecodes:** *"At `01:42`, trim the café clip 2s shorter"* beats *"somewhere near the middle"*.
- **Drop Timeline Markers (`M` in FilmCraft):** Type notes directly into markers at the playhead—Antigravity reads `.fcproj` markers directly!
- **Paste Screenshots:** A quick `Cmd+Shift+4` crop immediately shows framing or typography issues.
- **Share Visual References:** *"Match the card feel at `02:15` of this video"* (→ `/clone-graphic-style`).
- **Speak unfiltered by voice:** Raw gut reactions (*"this transition feels abrupt"*, *"that card looks cheap"*) are high-signal creative direction!
- **Call out what you LOVE too:** *"The memory dissolve at `00:48` is magic"* tells Antigravity to lock that pattern in as a signature move.

For every revision note, Antigravity confirms what it understood, executes the change, places a review marker, and renders a verification frame or preview slice.

---

## A10. Privacy and Ethics

- The human owns final authority over every frame. Enforce `Off_Limits` rules (`assert_no_private_residence_pii`) programmatically at pre-flight.
- **Permanent Residence Privacy:** Never expose private home street names, house/apartment numbers, license plates, personal IDs, banking screens, or private DM threads in video frames, voice-over, subtitles, GPX start/end pins, or public descriptions.
- **Other People:** Feature friends, family, children, or clients only with appropriate consent; when in doubt, ask first.
- **Intellectual Property:** Use only properly licensed music, SFX, and third-party clips.
- **Truthfulness:** Every quoted number (distance, watts, views, revenue, dates) must be factual and verified—never fabricate fake events with generative AI.

---

## A11. Plain-Language Glossary for the Human

- **Timeline (`Sequence`):** The horizontal workspace in FilmCraft where video, graphics, and audio tracks stack over time.
- **Track / Lane:** A horizontal row on the timeline (`V1`, `V2` for video/overlays; `A1`–`A4` for dialogue, music, SFX, and voice-over).
- **Cut / Splice:** The exact frame where one shot transitions to the next.
- **Angle:** Which camera position or focal-length framing is active.
- **Punch-In (`Crop`):** Scaling a 4K shot to `120%` (`1.2×`) to simulate a tighter second camera angle.
- **Multicam:** Multiple cameras recording the same moment simultaneously, synced on the timeline for seamless intercutting.
- **B-Roll (`Cutaway`):** Real-life video or photo placed over spoken narration to show what is being discussed.
- **Ken Burns Effect:** Smooth, subtle camera pan and zoom across a still photograph so it feels alive in `16:9` 4K.
- **Motion Design:** Purpose-built animated graphics, maps, gauges, and typography.
- **Rotoscope Mask:** Isolating a person from their background so giant text or graphics sit cleanly behind their shoulders.
- **Alpha Channel (Transparency):** Video (`ProRes 4444`) with a transparent background so graphics float cleanly over `V1` footage.
- **Log Profile (`S-Log`, `D-Log M`):** Flat, low-contrast camera recording preserving maximum highlight/shadow detail for color grading.
- **LUT (`Look-Up Table`):** Color transform turning flat gray Log footage into rich, natural Rec.709 color.
- **Render / Export:** Compiling the `.fcproj` timeline into a finished `.mp4` video file.
- **Codec (`H.264`, `HEVC`, `ProRes`):** How video frames are compressed (`ProRes` for lossless intermediate overlays; `H.264`/`HEVC` for YouTube delivery).
- **Bitrate (`Mbps`):** Megabits of data per second (`35–45 Mbps` keeps 4K cycling/foliage detail crisp on YouTube).
- **LUFS:** Perceived human loudness (`-14 LUFS` is the YouTube broadcast standard; `-16 LUFS` for clean voice-over stems).
- **dBFS (True Peak):** Maximum digital signal ceiling (`0 dBFS` distorts/clips, so masters cap safely at ≤ −1.0 dBFS).
- **Ducking:** Smoothly lowering background music volume (`6–14 dB`) whenever someone speaks, then swelling back up afterward.
- **MCP (Model Context Protocol):** The live local bridge letting Antigravity control FilmCraft, Lightroom Classic, and Epidemic Sound directly.

---

## A12. Final Pre-Publication Checklist

- [ ] Speech cut / `Storyboard.md` narrative arc approved by the human.
- [ ] All camera angles hold ≥ 3–4 s (or ≥ 1.5 s in fast action montages); zero 1-frame black gaps or orphan slivers.
- [ ] Motion graphics *show* objects/processes rather than walls of text; zero emojis in graphics.
- [ ] Faces unobstructed; corner PiP/GPX maps clear of critical underlying content; zero scalped heads on `4:3`/portrait stills.
- [ ] B-roll matches literal spoken meaning and chronology/GPX mileposts (`calibration_clock_only` shots excluded).
- [ ] Zero private residence PII, sensitive documents, or off-limits individuals (`assert_no_private_residence_pii` green).
- [ ] Music licensed & channel safelisted (zero Content ID global-block artists; zero monotonous track reuse from prior films).
- [ ] Master loudness verified via `ebur128` (`~ -14 LUFS`, True Peak ≤ −1.0 dBFS, clean speech intelligibility, zero clicks).
- [ ] All revision markers reviewed by the human.
- [ ] Export verified via `ffprobe` + sampled frames (resolution `3840×2160`, expected file size, both video & audio healthy).
- [ ] Title, localized composite thumbnails (`320px` mobile-legible), `.srt` subtitle files (`EN`/`UA`/`RU`), and `00:00` chapter timestamps ready.
- [ ] Outbound links in description tested and working.
- [ ] Post-upload check: YouTube scrub-bar chapters active, custom thumbnail sharp, 4K processing queued, visibility (`unlisted` / `private` / `public`) set per human instruction.
- [ ] `.fcproj` & `Storyboard.md` saved in `04_Project_Catalog/YEAR/<project>/`, reusable assets cataloged, new lore harvested into `my_digital_brain.md`.

---

## A13. Cutting Vertical Shorts & Reels From a Long-Form Film

A single long-form YouTube video yields **5–10 high-retention vertical Shorts/Reels (`9:16`)**, turning one shoot day into a full week of multi-platform discovery.

**How to Select Winning Moments:**
- A self-contained `15–60 second` insight or mini-story understandable with zero outside context;
- An arresting opening line (question, counter-intuitive claim, dramatic moment, or concrete metric);
- A clear micro-arc: `Mistake → Fix`, `Before → After`, or sudden real-life twist (e.g., *"Spotting a fallen brake pad at the gate!"*);
- Genuine human emotion, humor, or awe.

Present a ranked candidate table (`[In–Out | Opening Hook Line | Why It Hooks]`) and let the human pick which ones to cut.

**Vertical Reframing & Assembly Rules:**
1. Trim pauses tighter than long-form (`0.1–0.2 s`) while keeping word tails clean.
2. **Smart `9:16` Subject Tracking:** Center the speaker (or key action) cleanly in `1080×1920` / `2160×3840`, panning smoothly without jerky jumps if they move. (Offset side cameras often reframe to `9:16` beautifully!)
3. **Front-Load the Hook (`0–2 s`):** If the clip starts with *"So anyway, what happened was..."*, move the dramatic payoff line to Second 0.
4. **Safe-Zone Burned-In Subtitles (A14).**
5. **Native `9:16` Graphics:** Re-layout any motion overlays vertically at phone-legible scale—**never** shrink a `16:9` graphic into a tiny horizontal strip with black bars top and bottom!
6. Keep music slightly punchier under voice; end abruptly on the final beat (or loop the closing phrase seamlessly into line 1) rather than wasting 5 seconds asking people to subscribe.
7. Export `1080×1920` (or `2160×3840`), H.264, `15–25 Mbps`.

---

## A14. Subtitles Deep Dive

- **Where to Burn In vs. Upload Externally:**
  - *Reels / Shorts / TikTok (`9:16`):* Burn directly into video pixels (most viewers start watching muted).
  - *Horizontal 4K YouTube (`16:9`):* Keep video frames **clean (`burnCaptions: false`)** and upload external **`.srt` Closed Caption tracks** (`captions.en.srt`, `captions.ua.srt` → `uk`, `captions.ru.srt`) so viewers enjoy unobstructed 4K cinematography or toggle multi-language CC at will.
- **Text Fidelity:** Verbatim spoken meaning stripped of `"uhms"` and stutters; digits formatted cleanly; proper nouns, people, and toponyms verified against `my_digital_brain.md` (including phonetic localizations).
- **Phrase Chunking (Burned-In Vertical):** `2–4 words` per card, broken on natural grammatical boundaries (never split prepositions across cards like `"in / Mallorca"`).
- **Safe-Zone Placement (`9:16`):** Upper-lower chest level—strictly above the bottom `20%` (caption/scrub bar) and clear of the right `15%` (Like/Comment/Share buttons).
- **Typography:** Single bold grotesque (`Inter` / `SF Pro` / `Unbounded`), crisp white with subtle drop-shadow or translucent dark pill, optional single accent color on key words—zero bouncing rainbow emojis.
- Always inspect rendered sample frames to ensure captions never collide with faces or platform UI chrome.

---

## A15. Color Grading & HDR-to-SDR Consistency

- **Respect the Creator's Primary Camera Look:** Do not slap unsolicited creative LUTs onto main camera footage that is already shot in standard Rec.709 (`10-bit BT.709` on DJI Action 5 Pro or standard iPhone SDR).
- **Always Transform Log Footage:** Any `S-Log3`, `D-Log M`, `V-Log`, or `Apple Log` clip pulled from B-roll **must** receive its proper technical Rec.709 transform LUT so it never cuts in flat and milky.
- **Shot-to-Shot Continuity:** Match white balance and exposure gently across multi-camera angles (e.g., DJI Action Cam vs. BleeqUP Rover vs. iPhone) and multi-year flashbacks so cuts feel cohesive.
- **Natural Skin Tones:** Keep faces true-to-life—neither oversaturated orange nor lifeless gray.
- **Candid Stills & Restored Archival Scans:** Present smartphone snapshots honestly without heavy Instagram filters; for aged faded 1970s/1980s B&W or color prints, use `/restore-photos` (`memory_dissolve` from authentic B&W into natural warm color).
- **iPhone Dolby Vision / HLG HDR Caution:** When mixing HDR iPhone clips into a standard Rec.709 SDR sequence, explicitly tone-map color space to Rec.709 SDR so highlights don't render blown-out or washed-out on standard displays.

---

## A16. Studio File Templates

### 1. `GEMINI.md` (Workspace Root Map — Simplified Starter Template)
```markdown
# <Creator Name> — Antigravity Video Studio (`GEMINI.md`)

- **Creator & Channel:** <1-line bio, topics, primary audience & languages>
- **Editing Constitution:** `./editing_constitution.md` (and reference `./docs/Editing_Constitution_EN.md`) — read before cutting
- **Personal Corrections Log:** `./My_Personal_Rules.md` (or codified articles in `editing_constitution.md`)
- **Digital Brain:** `./my_digital_brain.md`
- **Storage & Archive Paths:** Configured in `./studio.conf` (Hot media: `~/Movies/`, Cold SSD: `/Volumes/...`, Lightroom `.lrcat`, `00_Archive_Indexes/`)
- **Audio Library:** `03_Audio_Library/01_Curated_BGM/` & `03_Audio_Library/02_SFX/catalog.json`
- **Secrets Protocol:** Inherited from shell environment via 1Password + `direnv` (`envvar:*`) or `.env` — never print secrets in chat or commit to Git

## Core Laws
- Never delete, move, or overwrite raw camera files or photo originals
- Pause at the human review gate before final 4K export and before any YouTube/Flickr upload
- Lock speech / `Storyboard.md` before laying down complex upper-layer animations
```

### 2. `My_Personal_Rules.md` (Accumulated Taste & Corrections Log)
```markdown
# My Personal Editing Rules (Compounds With Every Film)

## Speech & Narration
- …

## Camera Angles & Photo Choreography
- …

## Motion Graphics & Typography Style
- …

## B-Roll & Archival Flashbacks
- …

## Music, Ducking & Sound Design
- …

## Thumbnails, Titles & Localization
- …

## Revision History Log
### <YYYY-MM-DD>, "<Project Title>"
- "<Creator's exact feedback>" → <Permanent rule codified>
```

### 3. Project History Entry (`04_Project_Catalog/History.md` or `youtube_motion_index.jsonl`)
```markdown
## <YYYY-MM-DD> "<Video Title>" (<Format>, <Duration>)
- **Raw Sources:** `~/Movies/YEAR/<project>/`
- **Timeline & Spec:** `04_Project_Catalog/YEAR/<project>/<project>.fcproj` & `Storyboard.md`
- **Highlights Used:** <key flashbacks, GPX climbs, BGM tracks used (for non-reuse enforcement)>
- **Revisions Learned:** <brief summary>
- **What Landed Great:** <brief summary>
- **Published URLs:** <YouTube EN / RU / UA + Flickr URLs>
```

### 4. Secrets & Environment Variables (`1Password + direnv` or untracked `.env`)
*(Replaces plaintext `Доступы.md` so credentials never touch disk or Git)*
```bash
# Stored in 1Password vault "Private" as API_CREDENTIAL items titled "envvar:<NAME>"
# (or inside an untracked, gitignored .env file with chmod 600):
GEMINI_API_KEY=...                 # Google Gemini API & TTS
GEMINI_VOICE_ID=...                # Studio voice-over persona
EPIDEMIC_SOUND_MCP_API_KEY=...     # Epidemic Sound MCP music & 4-stem downloads
AUPHONIC_API_KEY=...               # Optional cloud studio voice cleanup
GOOGLE_OAUTH_CLIENT_ID=...         # YouTube Data API v3 OAuth client
GOOGLE_OAUTH_CLIENT_SECRET=...
FLICKR_API_KEY=...                 # Flickr headless video publishing
FLICKR_API_SECRET=...
```

---

## A17. Common Mistakes Self-Check Table (Antigravity, Audit Yourself!)

| Mistake | How It Manifests | The Right Way |
|---|---|---|
| **Over-aggressive speech cutting** | Chopped, breathless robotic sentences | Gentle `5–10%` trim, `0.2–0.3 s` pauses, cut strictly in silence valleys, show *"Before/After"* sample |
| **Animating before speech is locked** | One speech edit breaks 40 overlay timings | Lock speech-only timeline (or `Storyboard.md` cue groups) first, then add `V2`/`V3` layers |
| **Sub-second orphan angle flashes** | Camera flickers for `0.3 s` next to B-roll | Hold angles ≥ 3–4 s; snap B-roll dead-on cuts or leave ≥ 3 s clearance |
| **`1.2×` punch-in with zero headroom** | Top of speaker's hair/head gets scalped | Shift `Y` position downward when punching in to preserve natural headroom |
| **Decorative, irrelevant B-roll** | Pretty clip unrelated to spoken words | Match literal spoken meaning & exact GPX/chronological anchor |
| **Vertical `9:16` bars in `16:9` 4K** | Ugly black or static blur-pillarbox sidebars | Use horizontal `16:9` B-roll, full-bleed subject-aware Ken Burns, or intentional phone-bezel UI |
| **Stock footage over personal archive** | Generic strangers instead of real life | Query `00_Archive_Indexes/` & Lightroom `.lrcat` first; stock is strictly last fallback |
| **Writing text walls instead of showing** | Pop-up boxes repeating spoken transcript | Animate the real object & `Before → Action → After` transformation |
| **Empty frosted-glass filler cards** | Generic icon + exact spoken phrase | Reserve cards strictly for true multi-item lists or live telemetry HUDs |
| **Color emojis in motion graphics** | Cheap AI-template look / broken font glyphs | 100% crisp vector SVG icons only; strip emojis from timeline captions |
| **Overlay behind head on side angle** | Graphic floats awkwardly behind skull | Always place graphics *in front* of the speaker's gaze |
| **Speaker vanishes for 60+ seconds** | Endless slides with zero human connection | Add rounded bottom-right speaker PiP when full-screen scenes exceed `~15 s` |
| **PiP window blocks active UI/text** | Important corner folder/number covered | Hide or slide off PiP whenever bottom-right corner holds key content |
| **Double-mirror camera glitch** | Current talking-head inside graphic + PiP | Feature clips from *other* shoots/projects inside UI mockups |
| **Whoosh/SFX out of sync with motion** | Sound fires 8 frames early or late | Align `catalog.json` `peak_ms` directly to measured visual velocity peak |
| **Cartoon SFX & corny lo-fi music** | Serious film sounds like a kids' cartoon | Restrained adult foley + licensed chapter-matched instrumentals |
| **Music drowning out dialogue** | Viewers strain to catch words | `-20 dB` under continuous lessons, or smooth `6.5–14 dB` ducking ramps under vlog speech |
| **Overwriting asset under same filename** | NLE plays stale cached animation/audio | Save revised renders as `_v2.mov` / `_v2.wav` and reload `.fcproj` via `file.open` |
| **Blind full-timeline export** | Audio-only glitched `.mp4` or black gaps | Sync `filmcraft-cli` version, check 0-tick `V1` continuity, verify file size + `ffprobe` + frames |
| **Declaring *"Done!"* by faith** | Human spots obvious visual/audio defect | Inspect `render_frame` PNGs and `ebur128` loudness **before** reporting completion |
| **Blurry 3D-WordArt AI thumbnails** | Looks like spammy synthetic clickbait | Authentic sharp portrait + prop cutout / clean bold 2–4 word minimal type |
| **20-question bureaucratic surveys** | Human gets fatigued mid-session | Ask **1** focused question at a time; handle standard engineering decisions autonomously |

---

## A18. Pre-Shoot Preparation: Mind-Map Outline, Teleprompter & Checklist

Great edits are twice as fast when planned for 10 minutes before pressing Record:
- **Chapter Mind-Map (Tutorials & Deep Dives):** Sketch `7–12` steps, each with a clear title and `3–5` talking bullets. Speaking from a step map gives natural delivery *and* effortless chapter boundaries later.
- **Conversational Teleprompter Script (Optional):** If scripting, write in the creator's own spoken cadence—short punchy sentences, natural contractions, zero stiff corporate prose, broken into `1–2 minute` blocks with room to ad-lib.
- **Pre-Stage Visual Proof:** Open any apps/websites to be screen-recorded ahead of time (closing private tabs/notifications!), verify archival photos exist for stories you plan to reference, and double-check any stats you'll quote.
- **60-Second Pre-Record Checklist:**
  - Batteries charged, storage cards clear, `4K` resolution & uniform FPS set across all cameras, `AE/AF` locked (studio), lens glass wiped clean!
  - Wireless mic receiver active & transmitter unmuted (check BleeqUP/DJI wind-reduction setting); **10-second test clip played back with ears**.
  - Studio lights flicker-free; private documents/addresses out of background; phone in Airplane/Do Not Disturb mode.
  - Single sync clap at start of multi-cam studio take (or Garmin GPS locked outdoors).
- **Mistake Recovery While Rolling:** If you stumble over a sentence, simply **pause silently for `2–3 seconds`** and deliver the full sentence cleanly from the start—no need to stop the camera! That `2–3 s` silence valley makes the retake jump out instantly during automated speech cleanup.

---

## A19. Multi-Camera Synchronization, Multicam & Post-Publish Archiving

1. **Frame-Accurate Multi-Cam Sync:**
   - *Studio / Continuous Takes:* Compute audio cross-correlation / envelope alignment of each camera against the master microphone stem (verified visually to the single frame on the sync clap or sharp hand gesture).
   - *Outdoor Action / Cycling Multi-Cam (`DJI Osmo Action 5 Pro` + `BleeqUP Rover` + `iPhone 15 Pro` + Garmin `.gpx`):* Run `ranger-sync` at ingest to recover true millisecond UTC epochs from BleeqUP filenames, correct standby RTC oscillator drift against iPhone/GPX anchors, detect `multi_camera_overlaps` in `project_manifest.json`, and intercut A/B angles chronologically (**never rewinding physical time across a cut!**).
2. **Wireless Audio Drift Check:** Spot-check lip-sync at the start, midpoint, and end of long takes (`30–60 min`) in case independent crystal clocks drifted by a couple of frames.
3. **Named Multicam Angles in FilmCraft / Resolve:** Label tracks/angles descriptively (`1 Primary Wide`, `2 Primary 1.2x Punch-In`, `3 Side Offset`, `4 Forward 4K POV`, `5 Rover Eye-Level`) and log an editable angle switch plan.
4. **Spanned Camera Chapters:** Concatenate multi-GB spanned camera chapters (`DJI_001_01.MP4` + `_02.MP4`) seamlessly with zero dropped boundary frames before cutting.
5. **Post-Publish Storage Hygiene:**
   - Never touch raw camera files before final publication is verified!
   - After dual YouTube + Flickr release is verified live, `agvs_core.export_cleanup` automatically deletes multi-gigabyte rendered `.mp4` deliverables from `~/Movies/Exports/YEAR/` (while keeping `.fcproj`, `Storyboard.md`, `.srt` files, and thumbnails in `04_Project_Catalog/`), and completed raw media folders can either move intact to your cold external NVMe SSD (`/Volumes/Crucial-4T/Movies/YEAR/` via `/relink-archive`) or—with explicit human consent on giant 100 GB livestream ISOs—be losslessly trimmed (`-c copy`) to used segments ± 3 seconds.

---

## A20. Automated Headless YouTube & Flickr Upload by Antigravity

When configured, Antigravity handles end-to-end 4K uploads, multilingual localizations, `.srt` closed captions, composite thumbnails, and playlist assignment automatically via official APIs—eliminating tedious browser clicking:

1. **One-Time Google Cloud Setup (YouTube Data API v3):**
   - In **Google Cloud Console** (https://console.cloud.google.com): create a project → *APIs & Services → Enable APIs* → enable **YouTube Data API v3**.
   - Under *Credentials* → create an **OAuth 2.0 Client ID** of type **Desktop App**, and store `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` in 1Password (`envvar:*`) / environment.
   - Configure the OAuth Consent Screen (*External*, adding your Google email under Test Users—or *Published* so refresh tokens never expire every 7 days).
2. **One-Time Browser Authorization & Cached Refresh Token:**
   - On first run, sign in once via browser OAuth; the refresh token caches outside the Git repo at `~/.config/antigravity_youtube/token.json` (or `envvar:GOOGLE_OAUTH_REFRESH_TOKEN`) for zero-prompt future uploads.
3. **Safe Resumable 4K Upload (`/publish-youtube`):**
   - Enforces the mandatory human approval gate (`HumanApprovalRequiredError` blocks unapproved uploads).
   - Uploads 4K `.mp4` via resumable `16 MB` chunks as **`unlisted` or `private` by default**.
   - Populates Imperial-first (or localized) title, rich description with `00:00` timeline chapters, tags, category, custom `1920×1080` thumbnail (`thumbnail.jpg` / `_ru.jpg` / `_ua.jpg`), playlists, `localizations` (`en`, `uk`, `ru`), and `.srt` caption tracks (using SHA-256 hash caching so unchanged `.srt` files never burn `400`-unit `captions.insert` quota).
   - Supports **Option A** (single 4K master + multilingual `.srt` & metadata) and **Option B** (separate `EN`, `UA`, and `RU` voiced 4K editions cross-linked with staggered dual-public scheduling for ~2× organic Browse reach).
4. **Post-Upload Verification:**
   - Confirm 4K VP9/AV1 processing status, chapter markers on the watch page, thumbnail sharpness, and cross-link with `/publish-flickr` for family/classmate `_RU.mp4` viewing. *(Manual YouTube Studio action is only ever needed if setting up 3-way Thumbnail A/B "Test & Compare".)*

---

## Links

**Core Antigravity & NLE Stack**
- **Google Antigravity & Google AI Plans:** https://idx.dev / https://one.google.com/about/ai-plans
- **FilmCraft by ArtCraft (Releases & ArtCraft Launcher):** https://github.com/storytold/filmcraft/releases
- **Antigravity Video Studio (AGVS Open-Source Repo):** https://github.com/akomlik/antigravity-video-studio
- **BleeqUP Ranger/Rover Sync CLI (`ranger-sync`):** https://github.com/akomlik/bleequp-ranger-sync
- **Aqua Voice (Fast Voice Dictation):** https://withaqua.com
- **DaVinci Resolve (Optional Secondary NLE — Free & Studio):** https://www.blackmagicdesign.com/products/davinciresolve

**Sound, Voice & Licensed Music**
- **Igor Brekhov's Original *Конституция монтажа* & Free 209-Sound SFX Pack (Google Drive):** https://drive.google.com/drive/folders/1QJ5PFyerFwdyHY_K9luzCn26-TsH4lly
- **Epidemic Sound (Music, 4-Stems, SFX & Developer MCP):** https://www.epidemicsound.com
- **CreatorMix (Free Royalty-Free Creator Music):** https://creatormix.com
- **Auphonic (Cloud Studio Voice Cleanup):** https://auphonic.com
- **Artlist:** https://artlist.io
- **Musicbed:** https://www.musicbed.com

**Personal Archive Exports & Photo Catalog**
- **Adobe Lightroom Classic MCP (`@mskalski/lightroom-mcp`):** see [`../LR_MCP_INTEGRATION.md`](../LR_MCP_INTEGRATION.md)
- **Instagram — Export Your Information (Accounts Center):** https://accountscenter.instagram.com/info_and_permissions/
- **Google Photos Export (Google Takeout):** https://takeout.google.com
- **Telegram Desktop (Channel JSON/Media Export):** https://desktop.telegram.org

**Stock Footage & Motion Design References**
- **Pexels:** https://www.pexels.com
- **Pixabay:** https://pixabay.com
- **Mixkit:** https://mixkit.co
- **Coverr:** https://coverr.co
- **Artgrid:** https://artgrid.io
- **Pinterest (Motion & UI Design References):** https://www.pinterest.com
- **Higgsfield on YouTube (Offset Side-Angle & Motion Design Reference):** https://www.youtube.com/@HiggsfieldAI

**Core Media Utilities (Installed Automatically by Antigravity)**
- **Homebrew (macOS):** https://brew.sh
- **FFmpeg:** https://ffmpeg.org
- **whisper.cpp (Apple Silicon Metal Offline Speech Recognition):** https://github.com/ggml-org/whisper.cpp

**Publishing & Cross-Platform Distribution**
- **Google Cloud Console (YouTube Data API v3):** https://console.cloud.google.com
- **Flickr App Garden (Flickr API):** https://www.flickr.com/services/apps/create/
- **Metricool (Multi-Social Scheduling & Analytics):** https://metricool.com

---

## Original Source Attribution & Further Reading

Originally authored in Russian by **Igor Brekhov (`@igor_brehov`)** for his documentary guide [*"Как смонтировать с ИИ даже сложное видео. Полный гайд по AI Claude Code"*](https://www.youtube.com/watch?v=l30VMUhaff0) (original untranslated source preserved side-by-side at [`docs/Конституция_монтажа.md`](./Конституция_монтажа.md)):
- Igor Brekhov's subscription community (**ФАЗА** — deep dives into digital brain architecture, archival digitization, and AI creator workflows): https://fazabrehov.com
- Igor Brekhov's Telegram channel (original templates & lesson updates): https://t.me/brehovq

*Translated to English and adapted for **Google Antigravity + FilmCraft (ArtCraft)** in Antigravity Video Studio (`@akomlik`). Happy editing!*
