# AGVS EDITING CONSTITUTION (`editing_constitution.md` — v4.0 Reconciled Golden-Rule Edition)

**System:** Google Antigravity (`Gemini 4 Carbon / Argon` on Google AI Ultra) + `agvs_core/` v3 Declarative Engine  
**Golden-Rule Craft Reference:** [`docs/Editing_Constitution_EN.md`](./docs/Editing_Constitution_EN.md) (translated & adapted from [`docs/Конституция_монтажа.md`](./docs/Конституция_монтажа.md))  
**Digital Brain & SFX Catalog:** [`my_digital_brain.md`](./my_digital_brain.md) · [`03_Audio_Library/02_SFX/catalog.json`](./03_Audio_Library/02_SFX/catalog.json)  
**Storage Configuration:** [`studio.conf`](./studio.conf) (3-Tier Split: Studio Root `./`, Hot Media `~/Movies/`, Cold SSD `/Volumes/Crucial-4T/`)  
**Target NLEs:** **FilmCraft** (`filmcraft` MCP live bridge `127.0.0.1:9876` + `filmcraft-cli`, `.fcproj` v17) & DaVinci Resolve Studio (optional)

> **Why v4.0 Was Reconciled:** Earlier incremental additions accumulated 23 overlapping articles with conflicting still-framing rules, 3 competing music-ducking targets, over-narration of minor roadside glances, and PowerPoint-style wipe/push transitions that hurt pacing and cut live speech mid-phrase. This v4.0 Constitution reconciles our entire pipeline back to **clean documentary & cinema fundamentals** while preserving every proven AGVS hardware, telemetry, archival, and localization capability.

---

## ARTICLE I: STORY FIRST — THE SINGLE CONTROLLING IDEA (`СВЕРХЗАДАЧА`) & RUTHLESS CURATION

1. **One Film = One Controlling Idea (`Сверхзадача`):**
   - Every film—whether a 3-minute ride documentary, a travelogue, an archival retrospective, or a tutorial—must revolve around **ONE clear emotional or narrative thesis** agreed upon *before* scripting cuts.
   - During Stage 0 (`/storyboard`), propose 2–3 distinct candidate Controlling Ideas via `ask_question`. Once one spine is chosen, **every cut, voice-over line, and flashback (strictly capped at `1–2` earned flashbacks per short film) must advance that thesis**.
   - **Bank Tangents into `my_digital_brain.md`:** Never cram 4–5 competing stories into a single short film. Harvest extra memories, newly mentioned companions, cafés, passes, and gear lore automatically into [`my_digital_brain.md`](./my_digital_brain.md) for future films.
2. **Ruthless Editorial Curation Over "Tour-Bus Inventory":**
   - **Discovery != Inclusion:** Reverse-geocoding POV head-turns (BleeqUP Rover glances), mid-ride snapshots (`IMG_*.JPG`), and subclips (`>= 12s` contact strips via OpenStreetMap geometries) is **background research intelligence** so you never misidentify a landmark—**NOT** an obligation to include and narrate every creek bed, parking lot, or roadside glance!
   - Select **only the top `15%–25%` of shots** that raise emotion, humor, athletic tension, or visual beauty. If a clip does not move the story forward, leave it out.
3. **The 3-Stage Zero-IDE Pipeline & Mandatory Human Gates:**
   - **Stage 0 — `/storyboard <folder>`:** Runs `ingest_and_sync_media.py` (`ranger-sync` + `.HEIC` → `.jpg` + `.proxies/` contact strips + GPX anchors + Lightroom `.lrcat` spatial flashback scan + `strava_intel`), aligns on the Controlling Idea, co-designs `Storyboard.md` (synced to `04_Project_Catalog/YEAR/<project>/Storyboard.md`), and harvests new lore into `my_digital_brain.md`.
   - **Stage 1 — `/build-timeline <folder>` (Declarative Zero-Script Build + Autonomous Closed-Loop QA Gate):**
     - **Zero-Script Project Law:** Project folders in `04_Project_Catalog/YEAR/<project>/` are **100% declarative data** (`Storyboard.md` + `timeline_spec.json` + `narration_scripts.json`, using strictly relative paths via `studio.conf`—never per-project `.py` scripts and never hardcoded `/Users/...` paths).
     - Confirms choices one focused question per turn (`ask_question`: Primary Language, Music with `10s` speaker preview, HUD visibility, Publishing Mode).
     - Builds `<project>.fcproj` (`3840×2160` 4K UHD whenever sources exceed `1080p`), then **runs `agvs_core.qa_critic.run_autonomous_timeline_qa(project_dir, max_iterations=3)` BEFORE interrupting the human**—rendering a `1280×720` full-audio review proxy, executing `0`-token deterministic `ffprobe`/`ffmpeg` + manifest/spec audits and a fresh zero-history **Gemini 4 Carbon** cold-eyes multimodal video+audio critique, self-healing `timeline_spec.json` and rebuilding until **`P0 == 0` and `P1 == 0`** (`qa_audit_report.md` saved), then opens the verified `.fcproj` live in **FilmCraft** and **PAUSES at the Mandatory Pre-Render Gate**—never exporting MP4s until the human scrubs and approves the cut.
   - **Stage 2 — `/publish-youtube` & `/publish-flickr`:**
     - **Mandatory Pre-Upload Gate:** Never upload or flip privacy without explicit human sign-off (`HumanApprovalRequiredError`).

---

## ARTICLE II: SPEECH & DIALOGUE INTEGRITY — ZERO CLIPPED PHRASES

1. **The Cardinal Law of Speech Cutting — Cut Strictly in Silence Valleys:**
   - **NEVER guess speech `src_in` / `dur` from visual proxy frames or arbitrary round numbers (`4.0s`, `5.0s`)!** Every clip containing live human speech (`A1`) MUST have its spoken boundaries verified via word-timestamp transcription (`whisper-cli`) and acoustic silence detection (`240–3600 Hz` speech band).
   - **Pre-Roll & Tail Breathing Room:** Start live speaking cuts in a quiet valley `0.20–0.35s` *before* the opening consonant attack, and hold **`0.50–0.85s` past the final syllable's full acoustic decay**—never slicing across a word tail or inhale!
   - **Motivated L-Cut / J-Cut Audio Overhang Over Guillotine Chops:** If the visual cut on `V1` needs to move to a reaction shot, landscape, or cutaway slightly earlier, **let the complete spoken sentence finish naturally as an L-cut audio overhang (`stem_dur > cut.dur`)** with `12–25 ms` micro-fades (`afade`), rather than `atrim`-chopping the speaker mid-sentence at the video cut!
   - **Natural `1.00×` Speed & Sample-Accurate Trimming:** Never apply `atempo > 1.0` to human speech (`A1`) or synthesized narration (`A4`). Always trim camera audio via sample-accurate post-input `atrim=start=...:duration=...,asetpts=PTS-STARTPTS` (never keyframe-snapping input `-ss` alone on HEVC `.MOV`/`.MP4` containers).
2. **Two Distinct Speech Editing Modes by Format:**
   - **Mode 1 — Action, Cycling, Travel & Event Documentaries (`A4` Story Spine + Candid `A1` Sparks):**
     - Concise narrative storytelling rides on Studio-Dry **`A4` Voice-Over** (`-16.0 LUFS`), keeping every cue unhurried with **`≥ 0.7s` breathing margin** before scene transitions (and on bilingual `Option B` films, breaking narration into per-landmark `5–12s` micro-cues where `dur(cut_group) >= max(paced_dur_EN, paced_dur_RU) + 0.7s` so picture and voice never drift).
     - Reserve **`A1` live camera dialogue (`2.5s–18.0s` uncut at `1:1` lip-sync, `A4` silent)** for authentic human sparks: greetings, café/market banter, punchlines, toasts, and conversations with Nina or riding friends.
     - **Same-Language Live Dialogue Honor Law:** `A4` Voice-Over in language `L` must **NEVER** overlap live `A1` camera speech spoken in that same language `L`. When translating foreign-language camera speech (`edition_lang != spoken_lang`), duck `A1` by `-12 dB` beneath the translated `A4` cue.
     - **Zero Double-Voice Background Chatter:** Mute (`-60 dB`) unfeatured background talk/clatter on `A1` whenever `A4` VO is speaking; keep only clean road/ambient texture (`-28..-32 dB`) on non-speech outdoor shots.
   - **Mode 2 — Continuous Talking-Head Tutorials, Gear Reviews, Courses & Livestreams (Golden-Rule Monologue Mode):**
     - Clean raw microphone stem first (Auphonic *Studio Voice* or FilmCraft `Essential Sound` Dialogue chain, keeping raw scratch audio muted on backup).
     - **Gentle `5%–10%` Silence-Valley Trim:** Remove only `"uh"`/`"um"` filler islands, dead pauses (`> 0.35s` → compress to `0.20s`; breath pauses `> 0.60s` → `0.30s` **preserving the inhale**), false starts, and verbatim-aligned immediate stutters (`wav2vec2` / forced alignment), using `5–10 ms` micro-crossfades at every splice. If `≥ 20%` of duration was cut, stop—you are cutting meaning!
     - **🛑 Speech-Only Timeline Gate:** On talking-head monologues, show two 1-minute *"Before / After"* samples and get human `"OK"` on the **speech-only timeline** *before* building upper-track `V2` animations.
3. **No Silent Lip-Flap Law:**
   - Never place a selfie or close-up person clip on `V1` (or inside a silent bookend postcard) with muted audio while the person's lips are visibly talking to the lens. Either play their boosted speech on `A1`, trim strictly to a non-speaking smile/glance, or use a still/scenic shot.

---

## ARTICLE III: DYNAMIC PACING, HOOKS & CAMERA GRAMMAR

1. **Hook Within the First `0–5 Seconds` (Never Waste the Opening!):**
   - **Horizontal `16:9` Films:** The opening `3–5 seconds` decide whether a viewer stays. Open immediately with a **vivid human spark, striking visual reveal, or dramatic cold-open moment** (with `1.5s` of rising music before VO enters).
   - **Earned / Flexible Bookends (`agvs_bookends`):** Signature AGVS tilted-postcard bookends (`3.5s` intro / `4.5s` outro, camera audio muted via `anullsrc`) are great for cohesive trip/course series—**provided** the postcard window shows high-energy motion (never static setup footage or silent lip-flap) OR follows a punchy 3–5s cold-open hook! Always match bookend locality/topic (`PALM SPRINGS`, `CALIFORNIA`, `MALLORCA`, or `"style": "course"` with zero workout miles/elevation on non-workout films).
   - **Vertical `9:16` Shorts / Reels (`< 180s`):** Disable bookends (`bookends.enabled: false`), open Frame `0.0s` at peak action/tension, and fire the spoken hook at **`0.15s–0.30s`**.
2. **Rhythmic Pacing & Mandatory 4K Musical Breathing Swells:**
   - **Quantize Non-Speech Cuts to Musical Bars** (`60 / BPM`):
     - *Fast action / sprints / descents:* `1.8s–3.2s` (`4–6` beats), **except** featured hard-effort climbs/sprints which must show the complete effort arc (Article VII.4);
     - *Rolling travel / market / paceline B-roll:* `2.5s–4.5s` (`6–8` beats), breaking identical POV road geometry every 2 clips with a different camera angle, scenic wide, or detail shot;
     - *True-4K Scenic Vistas (`42"+` Smart-TV Cinema):* `5.0s–10.0s` unhurried holds;
     - *Photographic Stills:* **`4.0s–5.5s`** (`4.5s–6.0s` for multi-person archival group photos so viewers can actually take in faces without rushing);
     - *Minimum Cut Floor:* Never leave orphan sub-second camera flashes (`< 1.5s` in action montages; `< 3.0s` in talking-head switches).
   - **Mandatory VO-Free Musical Breathing Room (`≤ 55%` VO Coverage Cap):** Wall-to-wall narration kills musical momentum and exhausts viewers. Every ride/travel film MUST include **at least `2–3` intentional `15s–40s` VO-free visual + musical swells** where `A2` music rises to full open presence over crisp 4K movement.
3. **Field Action-Cam, Continuous Multi-Minute Roll Mining & Reveal Trim Laws:**
   - **Continuous `5–20+ Minute` Roll Mining (`agvs_core.ingest_sync.mine_continuous_roll_subclip_anchors`):** Because on-bike cameras roll continuously for `5–20+ minutes`, `/storyboard` MUST mine subclips (`>= 12s` contact strips + `project_manifest.json`) using **4 high-signal anchors** rather than clip starts (`src_in = 0.0`): **(a)** `whisper-cli` live speech / spoken *"voice-bookmark"* windows, **(b)** `editorial.max_power_w` / `max_speed_mph` peaks, **(c)** `>= 3.0s` lateral BleeqUP Rover head-turns, and **(d)** synchronized `multi_camera_overlaps` pairing forward Rover POV with rear-facing seat-tube Action 5 Pro companion/peloton reactions (`src_in_B = src_out_A - offset_b_minus_a_s`, strictly monotonic time, zero time-rewinds).
   - **Reveal Shot Landing Hold (`2.0–3.5s`):** On every tilt-up, pan-reveal, foreground-wipe, or pull-back clip, hold **`2.0–3.5s` AFTER the revealed subject settles cleanly in frame**—never chop right as the camera arrives!
   - **Landmark Dwell (`3.0–4.0s`):** Whenever narration names a specific building, café, sign, or ruin, ensure `[src_in, src_in + dur]` actually contains that landmark for at least `3.0–4.0s` (`recommended_in_s` verified via `*_head.jpg` / `*_strip.jpg`).
   - **Setup & Tail Hygiene:** Trim `0.5s` temple-tap edges on manually triggered BleeqUP clips; trim out solo mini-tripod *walk/ride-away* setup passes (cut in only after turning back *toward* the lens); trim parked `RockSteady` bike-lean Dutch tilts; crop handheld edge fingertips (`115%–125%`); and always pick the sharpest focus-locked take among multi-take iPhone pans (`3×` telephoto check).
4. **Studio Talking-Head & Screen-Recording Grammar (When Filming Indoors / Tutorials):**
   - Alternate `1.0×` primary wide with occasional **`1.2×` punch-ins** (`≤ 25%` of runtime, `3–12s` holds, max once per `15s`, **shifting Y downward so hair/headroom is never scalped!**), subtle `+3%` opening push-in, and periodic `30–45°` offset side B-camera breathers.
   - **Screen Recordings:** Show the full screen whenever demonstrating active software UI (even if the cursor pauses); cut to the full-screen speaker whenever a static mind-map/diagram has zero UI action; keep speaker webcam PiP 100% frame-locked.

---

## ARTICLE IV: STILLS, FLASHBACKS & ARCHIVAL RESTORATION — SEAMLESS WEAVING

1. **How to Weave Stills & Flashbacks Without Breaking Flow:**
   - **Earned Placement & Audio Bridges:** Never dump stills randomly mid-action just because a JPEG exists on the GPS corridor. Place stills at natural **narrative pause points** (summits, café stops, overlooks, reflective transitions, epilogues) or bridge them smoothly under a continuous `A4` voice-over sentence / `A2` musical phrase (**J-cut / L-cut audio continuity** makes visual switches between video and photography feel effortless!).
   - **Zero-Copy & Zero-Crop Archival Masters (`~/Movies/Archival_Pulls/`):** Query Lightroom Classic `.lrcat` (`find_gpx_flashbacks.py` `< 3s` spatial scan + `lightroom` MCP 4K export) via relative paths/symlinks—never copy heavy photos into project folders and never pre-crop sensor pixels on disk.
2. **Full-Bleed Subject-Aware Ken Burns Choreography (`agvs_core.still_choreography` — Single Source of Truth):**
   - **No Blur-Pillarbox on Photographs:** Photographic stills (`4:3`, `3:2`, `16:10`, `16:9`, `3:4`) render **full-bleed edge-to-edge in `16:9` 4K on `V1`**—using extra vertical height for natural camera travel (e.g., tilting up from bicycle/sign to smiling face with full helmet + sky headroom via Apple Neural Engine `Vision`). Reserve framed/pillarboxed cards strictly for vertical data charts (`blur_pillarbox_strict`), `< 1080p` archival WhatsApp/web video (`62%` `pip_card` with `8px` warm border), or intentional slanted Polaroid cut-ins over moving B-roll.
   - **Calm Documentary Motion + Mandatory `1.5–2.5s` Landing Hold:** Use gentle, unhurried **`4%–12%` scale/pan travel** across the 7 non-repeating Vision archetypes (`tilt_up_reveal`, `pull_out_from_subject`, `push_in_to_subject`, gentle lateral pans, `tilt_down_discover`, `diagonal_reveal_in`) following the 5-knot deceleration curve so motion **arrives and settles for `1.5–2.5s` BEFORE the cut ends**—never whipping violently across a short `2.5s` clip!
3. **Cinema-Grade Transitions Only (Ban PowerPoint Slideshow Wipes!):**
   - **Strictly Forbidden on `V1` Stills:** Do **NOT** rotate mechanical `push`, `slide`, `soft_wipe`, or blurry `blur_dissolve` transitions across photographs!
   - **Approved Cinema Transitions:**
     - **Within Action & Video Scenes (`85%+`):** Crisp, beat-aligned **hard cuts**;
     - **Entering/Exiting Stills, Era Shifts & Then-&-Now Match Cuts:** Clean, handle-safe **`0.55–0.85s` `film_dissolve` or `cross_dissolve`** (plus subtle warm `light_leak` *strictly* on rare multi-decade memory flashbacks, max 1–2 per film);
     - **Closing Shot:** Smooth **`1.5–2.2s` `dip_to_black`** synchronized with the master audio fade-out.
4. **Archival Photo Restoration & Authentic AI Boundaries (`agvs_core.photo_restore` & `AGVSRestore.lrplugin`):**
   - **Model-Agnostic & `0.00%` Face Stretch:** Configure restoration model in `studio.conf -> models.image_restore`, pad arbitrary darkroom aspect ratios onto exact grids before restoration and unpad afterward so faces never stretch, and stack `<OrigStem>-NN.jpg` derivatives at `Position #1` in Lightroom (`Label = "stack"` on underlying originals).
   - **Signature `"memory_dissolve"` & `"living_parallax"`:** Hold authentic original B&W scan for `~30%` (`1.2s`), then `1.0s` cross-dissolve into the restored color sibling under unified Ken Burns motion (reusing Lightroom siblings with zero extra API calls), or `<= 3%` subtle 2.5D depth parallax.
   - **Strict Ban on Synthetic "Plastic AI" People:** **NEVER** synthesize fake AI lip-sync, fake photorealistic B-roll of real people, or uncanny synthetic rider videos without explicit creative opt-in. For off-camera anecdotes lacking footage, use clean Warm Vintage editorial cards (`conceptual_illustration` stamped `AGVS ILLUSTRATED RECONSTRUCTION` with zero long English text paragraphs).

---

## ARTICLE V: MOTION DESIGN ("SHOW, DON'T WRITE") & SCREEN HYGIENE

1. **The Golden Rule of Graphics — Show Objects & Processes, Not Text Boxes:**
   - Viewers cannot read a paragraph and listen to narration simultaneously. Prefer **real visual proof** (actual photos, route splines, live interfaces, `Before → Action → After` animations) over static explanatory text boxes. Reserve on-screen text strictly for **2–4 word titles**, **first-appearance character badges** (*"Who's Who in the Frame"*, `3.0–3.5s`), and **concise metric/translation callouts**.
2. **One Focal Overlay at a Time & 35%+ Open Air (Zero Screen Clutter!):**
   - **Never stack multiple competing cards at once!** If a `V2` character/landmark badge or animated Climb Profile is active, suppress or relocate the `V4` telemetry HUD and `V2` corner route map so the 4K image breathes with **at least `35%–40%` unobstructed space**.
   - **Zero Color Emojis in Graphics:** Use 100% crisp vector SVGs or clean typography (`Inter`, `SF Pro`, `Helvetica Neue Bold`, `Unbounded`)—never pass Unicode emojis into timeline captions or Pillow cards (prevents `.notdef` tofu boxes and cheap AI aesthetics).
   - **Gaze & Occlusion Protection:** Never cover a human face; on offset side-camera shots, place graphics **strictly in front of the speaker's gaze** (never behind their head); on tutorials with full-screen graphics `> 15s`, show a rounded bottom-right speaker PiP (auto-hiding it whenever bottom-right UI content appears, and never duplicating the current talking-head camera inside an adjacent graphic).
3. **Track Architecture & Specialized AGVS Overlays:**
   - **`V1`:** Primary 4K cameras, full-bleed Ken Burns stills, bookends (`0`-tick gap continuity enforced via `verify_and_repair_v1_continuity`).
   - **`V2`:** **30fps ProRes 4444 Animated Widgets** (`animated_climb_profile`, `animated_stat_gauge`, `animated_lower_third` styled via `03_Style_Presets/` & `/clone-graphic-style`), Warm Vintage Parchment (`#F2ECE1` / `#B83A2A` crimson top bar / `#231F1D` espresso ink) character & flashback badges, and `3.5s` top-right GPX route progress maps. **Anti-Decimal-Speed & Anti-Redundant-HUD-Telemetry Law:** **NEVER** stamp fractional decimal speeds (`29.2 MPH`, `47,0 КМ/Ч`) or raw watt dumps (`262 W Avg / 450 W Surge`, `743 W Peak Power`) onto `V2` badges (`character_badge`, `landmark_badge`, `flashback_badge`) or bookend titles/labels/credits (`short_title`, `turnaround_label`, `studio_motto`, `cast_credits`, `steed_credit`)—let the `V4` Live Telemetry HUD carry exact live numbers while titles, credits, and `V2` story cards stay clean, human, and cinematic!
   - **`V3`:** **Deterministic 4K Pillow PNG Bilingual Speech Cards (`use_vector_gfx = False`, `max_chars_per_page = 48`):** Render whenever on-camera `A1` speech is in a language foreign to that video edition (including mixed-language cuts, verified via `ensure_foreign_speech_v3_cards`), using the **2-line bilingual hierarchy** (`Line 1: 60pt Crimson` spoken original above `Line 2: 76pt Espresso Bold` edition translation) and paginating multi-sentence dialogue cleanly with `0.0s` inter-page box flicker.
   - **`V4`:** **Half-Transparent (`50%` alpha) Smoothed 1Hz GPX Telemetry HUD:**
     - `≥ 40 m` horizontal grade smoothing + `3s` rolling power; auto-relocates `top_left` ↔ `bottom_right` to avoid covering riders/faces;
     - **Default `"off"` on narrative/historical/non-workout films**; in `"auto"` workout mode, turns ON above moving thresholds (`> 2.0 mph` ride / `> 1.5 mph` run / `> 0.8 mph` steep hike) and **terminates strictly on the exact cut boundary** whenever transitioning to a stationary stop or still photo.
   - **X3 Force / Biomechanical Telemetry Labs:** Default to **`16:9` 4K (`3840×2160`) Split-Screen Telemetry Lab** (`x3_left_viewport` raw `9:16` video on left + `x3_split_dashboard` 3-card workout/HRV/AI-coach panel on right + `V3` joint angle vectors, unlocking custom `16:9` YouTube thumbnails; side camera + `0°` head-on mirrored display for neck safety; explicit `Actual Band (App: Alias)` decoder). Use native `1080×1920` `9:16` (`upper_third` safe zone `y = 112..330`) only when targeting the cold YouTube Shorts shelf.

---

## ARTICLE VI: UNIFIED 4-TRACK BROADCAST AUDIO, MUSIC & SOUND DESIGN

*(Single canonical audio specification matching `agvs_core/audio_dsp.py`—superseding all legacy numbers.)*

1. **Music Sourcing, Anti-Monotony Non-Reuse & Content ID Blacklist:**
   - **Primary Broadcast Pool (`03_Audio_Library/01_Curated_BGM/`):** Sourced primarily via **Epidemic Sound MCP (`agvs_core.epidemic_sound` — safelisted on `@akomlik`, supporting `--similar` acoustic matching & 4-stem downloads)**, plus **CreatorMix** and **YouTube Audio Library**, organized across `01_Rolling_Cadence` (`110–125 BPM`), `02_Scenic_Wonder` (`80–105 BPM`), `03_Punchy_Climbs` (`120–140 BPM`), `04_Warm_Social_And_Retro` (`75–115 BPM`), and `05_Short_Transitions`.
   - **Personal Local iMusic Pool (`personal_music/<Artist>/<Album>/<Track>`):** `2,736` tracks resolved via `studio.conf` (zero copying into Google Drive). Use clean studio rock/pop tracks for high-energy climbs/descents or **diegetic live-moment sync (`agvs_core.rover_music_sync` across ALL cameras—Rover, DJI Stream `#0:1` chin Mic Mini, and iPhone venue clips, phase-locked within `~5–20 ms` via `ShazamKit`)**, while scoring quiet scenic overlooks and walks with melodic instrumentals.
   - **🛑 Content ID Global-Block Blacklist (Strictly Forbidden on YouTube):** **NEVER** place **AC/DC** (proven global block), **Led Zeppelin**, **Eagles / Don Henley**, **The Beatles**, **Pink Floyd**, **Metallica**, or **Prince** on a YouTube timeline—automatically substitute an acoustically matched Epidemic Sound track (`epidemic_sound --similar`).
   - **Mandatory Non-Reuse Law:** Never reuse the same background music track across projects in `04_Project_Catalog/`.
2. **Canonical 4-Track Loudness, Calibration & Ducking Spec:**
   - **`A1` (Live Camera Dialogue & Ambience):**
     - **Featured Live Speech (`boosted_dialogs`):** `120–170 Hz` high-pass indoors/stationary; on outdoor riding speech (`speed_mph >= 12`), enforce steep **`240 Hz` 4th-order Butterworth high-pass (`24 dB/oct`) + `-10 dB` dynamic inter-word wind expansion + `0.35s` head/tail & J/L crossfades** normalized to **`-16.0 LUFS`** (`≤ -1.5 dBFS` peak, `≤ 9 dB` RMS jump across hard cuts) with zero overlapping `A3` SFX.
     - Non-dialogue outdoor ambient riding texture: `-14 dB` fader (`-28..-32 dB` effective road/freehub presence) below `25 mph` (`40 km/h`); **`-24 dB` or Muted (`-60 dB`)** above `25 mph` (wind buffeting) or whenever open-ear Rover speaker music would acoustically clash with `A2`. Tame PiP smartphone B-roll music to `-6.5 dB` (`-30 dB` mean).
   - **`A2` (Background Music — `180 Hz` Midrange RMS + LUFS Ceiling + Balanced Anti-Pumping Ducking):**
     - Measure active `[bgm_in_s, bgm_in_s + dur_s]` slice behind a **4th-order `180 Hz` Butterworth high-pass (`24 dB/oct`)** so sub-bass never tricks the meter, applying `+1.5 dB` target offset + `1800 Hz (+2.0 dB)` presence EQ on mellow/chillhop tracks (`< 95 BPM`), `-2.0 dB` @ `2.2 kHz` midrange presence dip during `A4` VO over aggressive/rock BGM, `3s`-windowed dynamic intro lift (`≤ +8.5 dB`) on quiet song intros, and Mandatory Peak Headroom Guard (`≤ -1.5 dBFS`, or `≤ -2.0 dBFS` with EQ).
     - **Open Visual / Riding Swells:** **`-15.7 dB` (mellow) to `-17.2 dB` (standard)** `180 Hz` midrange RMS, strictly capped at **`max_riding_lufs = -15.5 LUFS`**.
     - **Speech & VO Ducking (`0.35s` smooth keyframed ramp, anchored at `source_in_ticks + local_ticks` in `.fcproj`):** Smooth **`11.0–12.5 dB` broadcast duck** (landing around **`-27 to -28.5 LUFS`** under `-16 LUFS` voice; `-20 dB` ambient offset on continuous 30-min talking-head lessons)—guaranteeing crystal-clear syllable intelligibility *without* dropping music into a dead, lifeless black hole! Merge speech windows closer than **`2.5s` (`BGM_SPEECH_MERGE_GAP_S = 2.5`)** so music stays on one smooth plateau across 1–2s breathing pauses instead of duck-pumping.
     - **Synchronized Clamping & Fades:** Clamp all audio tracks strictly to `total_v1_ticks` (`total_v1_dur_s`) so zero trailing black frames ever pad EOF; `0.8–1.5s` half-sine intro fade; single-source **`2.2s` half-sine master outro fade** reaching silence right as `dip_to_black` hits black.
   - **`A3` (Motion-Synced Adult Sound Design — `03_Audio_Library/02_SFX/catalog.json`):**
     - Subtle, adult foley (`-10 to -14 dB`, zero cartoon boings/pops), shifting `start_s = t_visual_peak_s - peak_ms / 1000.0` so the acoustic transient lands dead-on the visual velocity peak, and **never** firing over spoken dialogue.
   - **`A4` (Single-Pass Studio-Dry Voice-Over — `$GEMINI_VOICE_ID`):**
     - Standard/prompted Google Gemini TTS (`Charon` / `$GEMINI_VOICE_ID` via 1Password—never `type: "replicated"` raw voice cloning and never hardcoded `voice_*` IDs in Git), `speech_metadata.style` omitted for natural multi-sentence inflection, processed **strictly once** (`agvs_studio_dry=1`, `120 ms` tail consonant cushion) to **`-16.0 LUFS`**.
3. **Mandatory Post-Render Master `ebur128` Audit Gate:**
   - Before declaring any rendered `.mp4` export ready, measure the exported file via `ffmpeg -i out.mp4 -af ebur128=peak=true -f null -`: confirm **Integrated Master Loudness `~ -14.0 to -16.0 LUFS`**, **True Peak `≤ -1.0 dBFS`**, zero silence dropouts, and zero truncated sentences.

---

## ARTICLE VII & XIX: MULTI-CAMERA RIG, CONTINUOUS-ROLL MINING, GPX TELEMETRY & ATHLETIC GROUND TRUTH

1. **3-Camera Cycling & Off-Bike Rig, Matched 4-Hour Storage & Safety Guardrails (`agvs_core` Dec 2026 Field Standard):**
   - **Camera 1 — DJI Osmo Action 5 Pro (`DJI_*.MP4`, `128 GB` SanDisk Extreme + `47 GB` internal = `~3h 58m` matched to battery, `4K30 10-bit BT.709`, `RockSteady ON`, `Orientation Lock: AUTO`, `~92 Mbps` + DJI GPS Bluetooth Remote + DJI Mic Mini with furry windscreen & `Noise Cancelling: Strong` ON [yellow-green `TX1` LED] for `18–30+ mph` riding):**
     - **FOV Policy:** Default on-bike FOV is **`Wide`** (`Ultra-Wide` for tight rear-peloton drafting or fast twisty descents; `Standard (Dewarp)` indoors / architecture). Re-verify brake-hood / aero-bar edge clearance in `*_head.jpg` whenever filming on bikes other than the calibrated `2021 Trek Émonda SLR 9 Di2`.
     - **Two Bolted Bike Positions:** Stays bolted on the bike in **(a) Forward Under-Garmin (`83 mm` Cestbon Blendr)** or **(b) Rear-Facing Under-Saddle / Seat-Tube (`DJI Osmo Flexible Mount`)** tracking Nina or peloton riders behind.
     - **🛑 Strict Safety Rule:** **NEVER** suggest detaching the inverted under-Garmin magnetic clip while riding!
     - **Stopped Group-Café `OsmoAudio` Exception:** The one high-value reason to pop Action 5 Pro off the bike *after stopping* (e.g., at a noisy PCH group café stop) is to capture instant wireless table banter because `DJI Mic Mini` (`TX1`/`TX2`) is already paired directly to the camera via `OsmoAudio`.
   - **Camera 2 — BleeqUP Rover (`VIDEO_*.MP4` `2.7K` + `IMG_*.JPG`, `64 GB` onboard + helmet `Power Plus` battery pack, `Wind Reduction: OFF`, `Super Night Mode: OFF` in daylight/shade):** Primary forward eye-level POV and `3.5s` lateral head-turn camera—especially when Action 5 Pro is mounted rear-facing under the saddle (flag un-stabilized raw `mp42` `>60 Mbps` streams). **Hardware Fact:** BleeqUP's magnetic pogo-pin cable is **2-pin charge-only (NOT a USB data cable and never mounts as a Mac USB drive)**—all clips offload wirelessly over Wi-Fi via the BleeqUP iOS app (plug into external power before opening the app if battery is near empty).
   - **Camera 3 — iPhone 15 Pro + `CAMOLO MG-05` MagSafe Pocket Tripod (`IMG_*.MOV` / `.HEIC`, `BT.2020` HDR conformed to `Rec.709` SDR):** Primary off-bike sightseeing/dinner camera, rolling 1-hand jersey-pocket camera for downward pedal/wheel/shadow cutaways, and tabletop/wall 3rd-person group camera (putting Alexander *in* group shots; pairs with `DJI Mic Mini` USB-C `RX` at dial `0` for planned 2-person off-bike dialogues).
   - **Two-Person Conversation `.WAV` Backup Check:** On `DJI_*.MP4` clips, wireless **DJI Mic Mini** (`Stream #0:1` / `0:a:0`) is cleanest for solo riding commentary and diegetic music detection, while on 2-person off-bike conversations always compare companion **`DJI_*_D.WAV`** (onboard stereo mics; strictly excluded from music scanning!) so a companion standing `6–10 ft` away is never under-recorded.
2. **Simultaneous Multi-Camera Overlap & 180-Degree Reverse-Angle Intercutting Law (`multi_camera_overlaps`):**
   - **NEVER** place two overlapping clips sequentially in a way that rewinds physical time or GPX distance! Pair forward Rover POV with rear-facing seat-tube Action 5 Pro companion/peloton reactions via frame-locked forward A/B intercuts (`src_in_B = src_out_A - offset_b_minus_a_s`, strictly monotonic time, zero time-rewinds) or pick the single strongest angle.
3. **GPX Route Monotonicity, Physical Clock Integrity & Calibration Exclusion:**
   - Enforce `ranger-sync` physical non-overlap (`ts[i+1] - ts[i] >= dur[i]`), anchor $\ge 2$ unmistakable visual landmarks via `--gpx-anchor` at Stage 0 ingest, enforce strictly monotonic forward GPX mileposts (`RouteContinuityError` outside `150m` stop tolerance or explicit workout `"allow_out_of_order"`), and automatically exclude `bigclock.app` / clock-calibration stills (`calibration_clock_only: true`).
4. **Honest Athletic & Meteorological Storytelling (Zero Fake PRs, Zero Cryptic Jargon):**
   - **Genuine Hard-Effort Strava Gate (`segment_avg_watts >= 80% FTP` + `>= 3` attempts):** Never cite casual Zone 1/2 "fake PRs." On real hard efforts, **never cut mid-effort**—show the physical tell (out-of-saddle shadow/rocking) $\rightarrow$ crossing the physical crest/finish marker (`+2.5–4.0s` follow-through) $\rightarrow$ effort release, and honor **Garmin Manual Laps** over diluted Strava segment averages so VO never contradicts the live `V4` HUD (and don't robotically read out watts in VO when the HUD already shows them).
   - **Ground-Truth Weather:** Never cite sun-heated Garmin thermistor `<atemp>`; use `-- myWindsock.com Report --` or historical METAR / Open-Meteo station observations.
   - **Plain-Human Storytelling & Zero Decimal-Speed / Watt-Dump Clutter:** Never recite cryptic algorithm jargon (`Performance Condition -7`, `Firstbeat Stamina %`, `IF`, `TSS`, `HRV ms`) on screen or in VO—translate them into relatable human feelings (*"morning fatigue"*, *"empty legs"*). Never put fractional decimal speeds (`.X MPH`, `,X КМ/Ч`) or redundant watt readouts (`262 W Avg / 450 W Surge`, `743 W Peak Power`) into bookend titles, `turnaround_label`, `cast_credits`, `steed_credit`, or `V2` badges (use natural 5-unit conversational milestones like `30 MPH` / `45–50 км/ч` rather than scientific `29.2 MPH` or `29 MPH` when needed in prose, and let `V4` HUD display live telemetry). Do not repeat medical `"Zero-T"` / ADT themes unless explicitly requested.

---

## ARTICLE VIII: MULTILINGUAL LOCALIZATION (`EN` / `RU` / `UA`), PRIVACY & PUBLISHING

1. **Universal Edition Unit Law (`EN` = Imperial · ALL Non-English = 100% Metric):**
   - **English Master (`EN`):** Strictly **Imperial (`mi`, `ft`, `mph`, `°F`)** across VO, `.srt`, badges, HUD, bookends, and primary title (with metric in parentheses inside YouTube descriptions).
   - **Every Non-English Edition (`RU`, `UA`, `ES`, `DE`, `FR`, `IT`, etc.):** Strictly **100% Metric (`km`, `m`, `km/h`, `°C` / `КМ/Ч`, `ВАТТ`, `М`)** across spoken VO, `.srt` subtitles, `V2` cards, `V4` HUD (`live_hud_ru/`), and `V1` bookends (`_RU.mp4`)—zero spoken or visual miles/feet!
   - Use local ISO code **`ua`** across all studio files (`captions.ua.srt`, `*_UA.mp4`), mapping `"ua" -> "uk"` exclusively on the YouTube API wire.
2. **Spoken TTS Phonetics vs. Clean Written Orthography (`agvs_core.voice_profile.apply_tts_phonetics`):**
   - Keep standard orthography in `.srt` subtitles and metadata while rewriting TTS input for natural native pronunciation:
     - **First-Syllable Brand Stress (`RU`/`UA`):** **`Га́рмин` / `Га́рмін`** (never second-syllable `гарми́н`!) and **`Стра́ва`**.
     - **Living Spanish & Mallorquí *Yeísmo* (`ll` before vowel → `[j]`):** `Майорка`, `Пойенса` / `Поєнса`, `Сойер` / `Соєр`, `Йук`, `паэйя` / `паейя`, `чили рейено`, `тортийя` (never bookish `"ль"`); pre-consonantal `Valldemossa` → **`Валдемоса`**; `Búger` → **`Буже`** (`Boo-zhe` in EN TTS); `Alcúdia` stressed strictly on 2nd syllable (**`Al KOO dya` / `Альку́дья`**); `Bonaire` → **`Boh-nigh-reh`**.
3. **Permanent Home Privacy & Editorial Cleanliness (`agvs_core.config.assert_no_private_residence_pii`):**
   - **STRICTLY FORBIDDEN:** Never expose permanent San Jose home street names (`Doyle St`) or unit numbers (`#373`) in any frame, map, VO, `.srt`, `Storyboard.md`, or post (refer generically to *"West San Jose"*; temporary Palm Springs / Mallorca vacation streets are fine).
   - Never display the Russian state flag emoji anywhere (use neutral `🌐` / `🔊` icons), and keep Facebook posts to a single clean YouTube link (no secondary Flickr/RU clutter that breaks Facebook's `16:9` link preview card).
4. **Publishing Modes, High-Craft Thumbnails, CTR & Post-Publish Hygiene:**
   - **Clean Unburned 4K Master (`burnCaptions: false`):** Serve `EN`, `UA`, and `RU` captions via external `.srt` tracks (with SHA-256 hash caching to save YouTube API quota). Review on a single `unlisted` upload and flip that exact `video_id` to `public` to preserve watch-time velocity.
   - **`option_a` (Routine Rides & Workouts):** 1 clean 4K `EN` Master on YouTube (`EN`/`UA`/`RU` `.srt` CC) + `_RU.mp4` on Flickr (auto-rendering `_RU_1080p.mp4` via `PRESET_FLICKR_1080P_LANDSCAPE` whenever the 4K `_RU.mp4` exceeds Flickr's `< 980 MB` / `1 GB` upload cap).
   - **`option_b` (Epic / Signature Cycling Rides [e.g., *Indian Canyons PR*], Couples/Anniversary Films, Travelogues & Architecture — ~2× Organic Reach):** Dual **4K UHD** voiced editions on YouTube (`EN` 4K + `RU` 4K with localized `thumbnail_ru.jpg`, `universal_4k_remux` `0.2s` copy or full `localized_4k_render` `3840×2160`—never `ffmpeg -f concat` splicing and never `1080p` downscaling on YouTube) + Flickr `< 980 MB` `_RU` upload. Upload `_RU.mp4` initially `unlisted`, then **stagger `_RU.mp4` to `public` `18–24h` after `EN`** (`>= 12h` hard floor; zero subscriber push spam + ~2× organic Browse reach).
   - **Release Tiers (`main_feature` vs. `lab_exercise`):** Hardware/mic/FOV benchmarks, cockpit tests, and raw Simon Horrocks 9-day drills use `release_tier: "lab_exercise"`, which enforces `privacy_status = "unlisted"`, auto-inserts into the public playlist **`"AGVS Filmmaking & Gear Lab"`**, and skips Strava activity title overwriting unless `--sync-strava` is forced.
   - **Flickr Family Release (`/publish-flickr`):** Upload `_RU.mp4` to Flickr (`apkom`), auto-transcoding to `14 Mbps` `1080p` (`-c:a copy`) whenever the 4K file exceeds Flickr's `980 MB` / `1 GB` TCP ceiling, and print a clean WhatsApp snippet (never claiming "unblocked / no-VPN").
   - **Thumbnails & Mobile-Safe Titles:** `≤ 60` chars target (`65` max YouTube / `52` max Strava), pairing a genuine curiosity hook with explicit region/landmark + `18–24` specific SEO tags; sharp calm-expression portrait + story prop cutout + bold `2–4` word headline (`320px` mobile squint-tested; generate **3 layout/expression variants** on flagship films for YouTube Studio *Test & Compare* A/B testing!). Keep personal Facebook promos `≤ 3 lines` (plus admin-safe local-intel *Mallorca Cycling* group Option 4 with link in First Comment).
   - **Post-Publish Cleanup & Road-Trip Offline Mode (`agvs_core.export_cleanup` & `roadtrip_offline`):** Auto-delete multi-GB `.mp4` files in `~/Movies/Exports/YEAR/` **only after** both YouTube and Flickr confirm live publication (preserving `04_Project_Catalog/` & raw media); use local Apple Metal `whisper-cli` + `ollama` (`gemma3:12b`) when offline on road trips and defer 4K uploads to destination Wi-Fi.

---

## ARTICLE XXI: PROJECT-WIDE MULTI-CHAT FIFO RELEASE GATE & AGENT PUSHBACK LAW

1. **Single Locked Dual-Lane (`EN` / `RU`) FIFO Gate & Singleton `launchd` Dispatcher (`agvs_core.release_pacing`):**
   - Because films are edited concurrently in isolated chat threads—and holding queued uploads as `unlisted` keeps Strava Line-1 links, Part 1 ↔ Part 2 links, and Option B language comments live immediately (unlike YouTube's `private`-only `publishAt`)—**all chats coordinate through ONE `fcntl.flock`-locked state** (`~/.config/antigravity_studio/release_gate.lock`, `public_release_ledger.json`, and `release_queue.json`) serviced by **ONE singleton `launchd` heartbeat** (`~/Library/LaunchAgents/com.akomlik.agvs.release-queue.plist`, running `agvs-release-queue run` every 15 minutes + on wake).
   - **STRICT BAN ON AD-HOC SCHEDULERS:** **NEVER** create custom `~/Library/LaunchAgents/*.plist` files, `~/.local/share/agvs_scheduled/*` scripts, `cron`/`at` jobs, or background `sleep` flip scripts in any chat!
   - **Contention-Aware Daytime FIFO Allocation (`07:30–20:00` Local Time):** Always inspect `./.venv/bin/agvs-release-queue status` before publishing and enqueue delayed `unlisted -> public` flips via `./.venv/bin/agvs-release-queue enqueue --metadata <path>` (or `--enqueue-option-b` / `upload_youtube_api.py --enqueue-fifo`). The allocator simulates across **both** past releases and pending reservations from other chats, assigning the earliest conflict-free `07:30–20:00` local daytime slot and automatically rebalancing remaining items on wake-from-sleep or urgent overrides.
2. **Mandatory Collision Guard (`ReleaseCadenceChallengeError`):**
   - Block any `public` upload or `unlisted -> public` flip (unless `--force-immediate-public` is explicitly passed) if ANY of these collisions occur against past ledger releases **or** pending cross-chat FIFO reservations:
     - **(a) Same-Language Collision (`< 36h`):** Another `main_feature` in the **same audio language** (`EN` vs `EN`, or `RU` vs `RU`) went `public` within `36 hours`.
     - **(b) Same-Project `Option B` Sibling Collision (`< 12h`):** The `EN` or `RU` counterpart of the same film went `public` `< 12 hours` ago (`≥ 18h` FIFO stagger recommended).
     - **(c) Daily Cap Exceeded:** More than `1 EN` and `1 RU` (`2` total) public flips in any rolling 24-hour window.
     - **(d) Lab Leak:** `release_tier == "lab_exercise"` is being set to `public`.
     - **(e) Cross-Chat FIFO Queue Ahead:** Another chat already has an earlier `pending` reservation waiting in the same language lane.
3. **Mandatory "Challenge the Operator" Agent Pushback Rule (`ask_question` Gate):**
   - Even if Alexander explicitly says *"make both public"* or *"publish Part 1 and Part 2 now"* in chat, the agent **MUST NOT** blindly pass `--force-immediate-public`!
   - Pause and challenge once via `ask_question`, showing the exact collision + next open FIFO slot and recommending keeping the video `unlisted` and enqueuing via `agvs-release-queue enqueue`; only pass `--force-immediate-public` if Alexander explicitly overrides that warning card.

---

## ARTICLE XXII: AUTONOMOUS CLOSED-LOOP MULTIMODAL QA CRITIC & V3.2 BROADCAST GUARDRAILS (`agvs_core.qa_critic`)

1. **Mandatory Closed-Loop Self-Healing Before Human Sign-Off (`run_autonomous_timeline_qa`):**
   - **Never hand a defective first draft to a human reviewer!** Because authoring agents suffer confirmation bias over text-only JSON timecodes, every Stage 1 build MUST execute up to `max_iterations = 3` autonomous QA & self-healing passes (`agvs_core.qa_critic.run_autonomous_timeline_qa`) **before** presenting the Mandatory Pre-Render Gate:
     1. **Fast `1280×720` Full-Audio Review Proxy (`<project>_qa_proxy.mp4`):** Rendered to `~/Movies/Cache_And_Previews/` (`h264_videotoolbox`, `30 fps`, real mixed broadcast audio `full_audio_<lang>.m4a`/`.wav`) with actual `V1` cuts (`rotation_deg`, Ken Burns stills, bookends, `dualcam_*` split-screens), `V2`/`V3` badges & bilingual cards, and `V4` HUD/maps.
     2. **Deterministic `0`-Token Technical & Continuity Audit:** Hard-fails (`P0`/`P1` `QADefect` with structured `QASpecPatch`) on:
        - Frame-accurate GOP decode errors / HEVC macroblock datamosh (`ffmpeg -v error -f null -` clean; zero non-keyframe `-c:v copy` subclip trims);
        - Audio/video duration mismatch (`total_v1_ticks == max_audio_track_ticks`), trailing `blackdetect` frames at EOF, or closing `bookend_outro` legible hold `< 4.5s` (`5.5s` asset with `≤ 0.8s` tail `dip_to_black`);
        - Mid-word `A1` cut terminations vs `whisper-cli` word timestamps (`≥ 0.50s` silence-valley hold + `0.35s` audio J/L crossfades; L-cut overhangs blocked only by active `boosted_dialogs` or same-language VO, never by ambient road noise);
        - Outdoor wind-roar walls (`speed_mph >= 12` requires steep `240 Hz` 4th-order HPF + `-10 dB` inter-word wind expansion + `0.35s` head/tail fades), `A1` RMS jumps `> 9 dB` across hard cuts, BGM duck-pumping in `< 2.5s` breathing pauses (`BGM_SPEECH_MERGE_GAP_S = 2.5`), rock midrange masking under `A4` VO (`-2.0 dB` @ `2.2 kHz`), or TTS vocal-fry tail collapse (`audit_tts_vocal_fry_tail`);
        - Uncaptioned foreign-language `whisper-cli` speech segments on `A1` (including mixed-language cuts) or `V3` speech cards rendered in shrinking vector mode instead of deterministic 4K Pillow PNG (`use_vector_gfx = False` on `V3`, `max_chars_per_page = 48`, **2-line bilingual hierarchy**: `Line 1: 60pt Crimson` spoken original above `Line 2: 76pt Espresso Bold` edition translation);
        - VO-to-telemetry peak drift `> 3.0s` when narration cites speed/wattage (`mph`, `km/h`, `W`), downward/flash cuts `< 2.0s`, duplicate source time-ranges across cuts / `dual_cam_composites` / bookends, missing per-panel split-screen corner labels (`HB · LOCKED` / `WIDE · LEAN`), frozen bookend Polaroid frames, clipped map pins / blank unshaded offline basemaps, `> 6` outro credit bullets (`44–50pt` single-line cap, zero verbose `myWindsock`/`CdA` dumps), or `P2` `redundant_telemetry_in_card_or_bookend` fractional decimal speeds (`29.2 MPH`, `47,0 КМ/Ч`) & raw watt dumps (`262 W Avg / 450 W Surge`, `743 W Peak Power`) in bookend titles/labels/credits and `V2` badges.
     3. **Cold-Eyes Zero-History Gemini 4 Carbon Multimodal Critique (`google-genai` Files API):** Uploads `<project>_qa_proxy.mp4`, polls until `ACTIVE`, prompts a fresh zero-context **Gemini 4 Carbon** call (`response_schema=QAReport`) to inspect every second of video and audio for 90-degree sideways/upside-down clips, fingers/hands/gravel lens occlusion during rig swaps, downward pavement flashes, datamosh smears, badge collisions, duplicate B-roll, mid-word chops, wind walls, missing bilingual cards, and sprint VO lag, and deletes the remote file in a `finally` block.
     4. **Declarative Self-Healing (`apply_qa_patches_to_timeline_spec`):** Automatically heals `timeline_spec.json` (trimming/dropping/covering occluded, sideways, or `< 2.0s` flash cuts, replacing duplicate subclips from unused `project_manifest.json` anchors, extending speech cuts to `whisper-cli` silence valleys, aligning lagged `vo_cues` to GPX peaks, injecting missing `V3` bilingual cards, and monotonically re-sequencing timeline offsets), rebuilds `.fcproj` + audio mixes + proxy until **`P0 == 0` and `P1 == 0`**, and logs every pass in `04_Project_Catalog/YEAR/<project>/qa_audit_report.md`.
2. **Mandatory Release Documentation & Gemini Notebook Sync Gate (`v3.x -> v3.y`):**
   - Every minor or major AGVS engine release (`3.1 -> 3.2 -> 3.3...`) MUST update in lockstep: **(a)** `studio.conf`, `pyproject.toml`, `agvs_core/__init__.py`, and `agvs_core/config.py`, **(b)** `GEMINI.md`, `editing_constitution.md`, and affected `.agents/skills/*/SKILL.md`, **(c)** `README.md` and `STUDIO_EVOLUTION_ROADMAP.md`, **(d)** `docs/AGVS Operator Field & Release Playbook.gdoc` (`1HMAHriMA6eaKiKeJYKlzpAEcyj3aeYFUcy6WMerYJfo`), and **(e)** the workspace-bound **`Photo and Video` Gemini Notebook (`711e7ff4-564b-4edd-9579-aac6a6d067f4`)**—deleting superseded source versions and re-syncing `GEMINI.md`, `editing_constitution.md`, `README.md`, and `STUDIO_EVOLUTION_ROADMAP.md` so NotebookLM chats never cite outdated architecture notes.

---

## ARTICLE IX: PRE-FLIGHT FACT VERIFICATION CHECKLIST (NEVER SAY "DONE" BY FAITH)

Before presenting a timeline or export to Alexander, verify **by fact**:
- [ ] **Single Controlling Idea (`Сверхзадача`):** Tangents cut; flashbacks $\le 1–2$ and emotionally bridged via J/L-cuts.
- [ ] **Zero Clipped Speech:** Every live `A1` phrase verified in silence valleys (`+0.5–0.85s` tail hold or L-cut overhang + `12–25 ms` micro-fades); `A4` VO has `≥ 0.7s` breathing margin; zero same-language `A4`/`A1` overlap; zero silent lip-flap.
- [ ] **Clean Visuals & Transitions:** `0`-tick `V1` black gaps; rendered sample frames (`render_frame`) inspected at start/mid/hold of stills & overlays (zero scalped heads/helmets, zero covered faces, `1.5–2.5s` still landing holds, `2.0–3.5s` video reveal holds); **zero** tacky `push`/`slide`/`soft_wipe` still transitions; one overlay focal point at a time (`≥ 35%` open screen air).
- [ ] **Physical & Telemetry Ground Truth:** Monotonic GPX mileposts; zero time-rewinding multi-cam overlaps; `bigclock.app` excluded; Strava segments `≥ 80% FTP` carried past the crest; `EN` Imperial / `RU`+`UA` 100% Metric; `assert_no_private_residence_pii` clean.
- [ ] **Measured Master Audio (`ebur128`):** Music non-reused & Content-ID safe; `2–3` genuine `15–40s` VO-free musical swells; exported master verified at **`~ -14 to -16 LUFS` integrated / `≤ -1.0 dBFS` True Peak** with zero clicks or dropouts.
