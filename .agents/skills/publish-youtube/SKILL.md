---
name: publish-youtube
description: Generates Imperial-first YouTube metadata, clean 00:00 chapters, EN/UA/RU localizations & .srt subtitle tracks, and localized 16:9 Composite Thumbnails from Storyboard.md and the .fcproj timeline, then uploads 1 (en_only / option_a) or 3 (option_b) 4K editions to YouTube via headless YouTube Data API v3.
---

# Stage 4: YouTube Metadata, Composite Thumbnail & Multi-Language Upload (`/publish-youtube`)

## Purpose
Turns any finished 4K `.mp4` export and `.fcproj` project into a complete YouTube release package (`youtube_metadata.json`, `captions.en.srt`, `captions.ua.srt`, `captions.ru.srt`, and `thumbnail.jpg` / `thumbnail_ua.jpg` / `thumbnail_ru.jpg`) and publishes it to YouTube using the YouTube Data API v3.

## Key AGVS v3.1 Rules (`agvs_core.youtube_pub`, `agvs_core.release_pacing` & `publish_service`)
1. **Mandatory Human Approval Gate, Release Tiers (`main_feature` vs. `lab_exercise`) & Default `unlisted` Visibility:**
   - Never upload without explicit human sign-off (`HumanApprovalRequiredError`). Default all uploads to `privacy_status: "unlisted"` so pinned language-switcher comments and link previews work immediately without HTTP 403.
   - **`release_tier: "lab_exercise"` (Hardware/Mic/FOV Benchmarks, Cockpit Tests, Raw Simon Horrocks 9-Day Drills):** Enforces `privacy_status = "unlisted"`, automatically inserts the video into the public playlist **`"AGVS Filmmaking & Gear Lab"`**, and skips Strava activity title overwriting unless `--sync-strava` is explicitly forced.
   - **Active Release Air-Traffic Control & Cross-Chat Dual-Lane FIFO Gate (`ReleaseCadenceChallengeError`, `release_gate.lock`, `public_release_ledger.json` & `release_queue.json`):**
     - **STRICT BAN ON CUSTOM `launchd` / `cron` / `sleep` SCRIPTS:** **NEVER** create custom `~/Library/LaunchAgents/*.plist` files, `~/.local/share/agvs_scheduled/*` scripts, or ad-hoc background timers in any chat thread! One permanent singleton `launchd` heartbeat (`com.akomlik.agvs.release-queue`, running `./.venv/bin/agvs-release-queue run` every 15 minutes + on wake) already services all chats on this Mac.
     - **Pre-Publish Global Board Check:** Before uploading or flipping any video, run `./.venv/bin/agvs-release-queue status` so this chat sees what other isolated chat threads have already published or queued.
     - Blocks back-to-back `public` uploads or `unlisted -> public` flips (unless `--force-immediate-public` is explicitly passed) on ANY of 5 collisions:
       - **(a) Same-Language Collision (`< 36h`):** Another `main_feature` in the same audio language (`EN` vs `EN`, or `RU` vs `RU`, e.g. weekend Part 1 & Part 2) went `public` `< 36 hours` ago.
       - **(b) Same-Project `Option B` Sibling Collision (`< 12h`):** Counterpart `EN` or `RU` edition of the same film went `public` `< 12 hours` ago.
       - **(c) Daily Cap Exceeded:** More than `1 EN` and `1 RU` (`2` total) public flips would occur in the same 24-hour window.
       - **(d) Lab Leak:** `release_tier == "lab_exercise"` is requested as `public`.
       - **(e) Cross-Chat FIFO Queue Ahead:** Another chat thread already queued an earlier `pending` video in the same language lane.
   - **🛑 Mandatory Agent `ask_question` Pushback Rule (Article XXI):** Even if Alexander explicitly says *"make both public"* or *"publish Part 1 and Part 2 now"* in chat, the agent **MUST NOT** blindly pass `--force-immediate-public`! It MUST pause and challenge the request once via `ask_question`, showing the exact timestamp collision + next open FIFO slot and recommending keeping the video `unlisted` (cross-links work immediately!) and enqueuing via `agvs-release-queue enqueue`; only pass `--force-immediate-public` if Alexander explicitly overrides that warning card.
   - **Project-Wide Locked FIFO Queue CLI (`./.venv/bin/agvs-release-queue`):** Reserve the next conflict-free `07:30–20:00` local daytime slot under `fcntl.flock` via `agvs-release-queue enqueue --metadata ...` (or `agvs-release-queue --enqueue-option-b --metadata ...`, or `upload_youtube_api.py --enqueue-fifo`), inspect global state & next open EN/RU slots with `agvs-release-queue status` / `doctor`, rebalance after edits with `agvs-release-queue rebalance`, and manage the singleton daemon via `agvs-release-queue install-daemon --purge-rogue`.
2. **Mobile-Safe Title Length (`<= 65` Chars YouTube / `<= 52` Chars Strava), Dual Search + Browse Titles & 18–24 Tag SEO Minimum:** Keep all primary & localized YouTube titles **`45–60` characters (`65` hard max via `compact_mobile_video_title()`)** and synced Strava titles **`<= 52` characters (`clean_strava_title_from_video_title()`)** so mobile screens never truncate with `...` (put wattage/speed stats on the thumbnail pill badge instead of stuffing a 95-char list into the title!). Combine a universal curiosity hook or hidden road discovery (`Rode with a Pro`, `Hidden 11.2% Mallorca Stone Wall`, `Passing Bruce on Coll de Sa Batalla`) with **explicit region (`Mallorca`, `Palm Springs`) + recognizable climbs/towns** rather than vague lifestyle/inside-joke phrases, front-loaded date stamps (`YYYY-MM-DD · ...`), or repetitive `"<XXX>W Sprint..."` openings (let the thumbnail pill badge carry raw numbers like `840W | 11.2%` and optionally stamp a consistent trip series pill like `MALLORCA • FALL 2026`). Always populate **18–24 targeted SEO tags** (`< 480` chars: broad `Mallorca cycling` / `cycling Mallorca` / `Mallorca road cycling` + exact towns, climbs, cafés, featured riders, and gear) instead of 6 generic defaults. Do **not** repeat `"Zero-T"` / ADT in titles, descriptions, or Facebook copy (`2026-11-05` Coll de Femenia already covered that chapter). Archive date titles are preserved in `title_alternatives` and `recordingDetails.recordingDate`. Always flip the reviewed `unlisted` upload directly to `public` rather than re-uploading so 100% of watch-time velocity stays on a single `video_id`.
3. **Automated Pinned Language Switcher + Engagement Question Comment:** When uploading, `upload_youtube_api.py` posts a top-level pinned comment linking alternative language editions (and/or Flickr) plus an optional 1-line friendly viewer question to encourage early replies.
4. **Strict ISO Code `ua` for Ukraine Locally:** Always use `ua` (`UA`) in all local filenames (`captions.ua.srt`, `voiceover_ua_part1.wav`, `thumbnail_ua.jpg`, `_UA.mp4`) and `Storyboard.md` / `youtube_metadata.json` keys. `agvs_core.youtube_pub` automatically translates `"ua" -> "uk"` exclusively at the YouTube Data API v3 wire boundary, with SHA-256 `.srt` hash caching to save 1,200 API quota units on updates.
4. **YouTube Chapter Parser & Zero-Russian-Flag Rule:**
   - **Never use the Russian state flag emoji** anywhere in Facebook posts, YouTube descriptions, YouTube comments, Flickr descriptions, or studio files; use neutral `🌐 ПО-РУССКИ` / `🔊` icons instead.
   - **Never mention `RU` / Russian or paste Flickr links on Facebook:** Facebook posts carry only the single clean YouTube URL (guaranteeing the 16:9 `YOUTUBE.COM` composite thumbnail card) and note that captions and links to other language versions are inside the YouTube description and comments.
   - YouTube uses the **last** `00:00` timestamp block in a video's description to label the scrub-bar chapters. Therefore, inline `🇺🇦 УКРАЇНСЬКОЮ` and `🌐 ПО-РУССКИ` blocks inside the English description must **never** include `00:00` chapter lists (localized chapters belong strictly inside `localizations["ua"]` and `localizations["ru"]`).
5. **Mandatory Recording Date (`recordingDetails.recordingDate`):** Every uploaded or updated video (including `EN`, `UA`, and `RU` editions) MUST set `recordingDetails.recordingDate` (`YYYY-MM-DDT00:00:00.000Z`, derived from `recording_date` in `youtube_metadata.json` or the `YYYY-MM-DD` project folder prefix) via `part="snippet,status,localizations,recordingDetails"`.
6. **Environment Inheritance & Zero-File 1Password Integration:** Set `GEMINI_API_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, and optionally `GOOGLE_OAUTH_REFRESH_TOKEN` via your preferred environment manager (`direnv` + 1Password `envvar:*` protocol). When `GOOGLE_OAUTH_REFRESH_TOKEN` is present in the environment, credentials refresh completely in-memory with zero tokens or json files stored on disk. If absent, it safely falls back to caching in `~/.config/antigravity_youtube/token.json`.
7. **Automated Facebook Promotional Package (`facebook_promo.md` — Strict `≤ 3-Line` Visual-First Law):** Automatically generates concise, visual-first Facebook copy (`≤ 3` lines total, `< 165`-char story teaser so Facebook **never** collapses behind `… See more` or pushes the photo/thumbnail & `👍 ❤️ Comment` bar below the viewport, proven by the Dec 2026 `20 vs. 10` fireplace photo vs. long-text A/B finding), saving to `04_Project_Catalog/YEAR/<project_name>/facebook_promo.md` and printing the ready-to-copy box directly to the console:
   - **Option 1 (3-Line Direct YouTube Link Card — Default):** 1-sentence curiosity teaser (`≤ 165` chars, never spoiling the whole film in a multi-paragraph essay) + 1-line CTA (+ optional Strava link) + clean YouTube URL on Line 3 (without attaching separate photos, so the 16:9 `YOUTUBE.COM` composite thumbnail dominates `80%+` of the card).
   - **Option 2 (Native Hero Photo + 2-Line Teaser + Link in First Comment — Maximum FB Reactions):** Upload 1 hero photo natively (`2×` Facebook friend-feed distribution) with 2 teaser lines ending `"🎬 Full 4K film in the first comment 👇"`, and drop the YouTube link in `first_comment`.
   - **Option 3 (Compact 3-Line Bilingual Card):** 1-line EN teaser + 1-line UA/RU teaser + `🎬 4K: <URL>` (`≤ 3` lines total).
   - **Option 4 (Mallorca Cycling Facebook Group — 3-Line Peer Hook, Zero Hashtags):** Concise 3-line peer rider hook + community question + `first_comment` YouTube link (attach 2–3 ride photos, never `#procyclehire`, max 1–2x/week).

## Step 1: Generate Metadata Package, `.srt` Tracks & Composite Thumbnail
Run `generate_youtube_metadata.py`:
```bash
./.venv/bin/python ./.agents/skills/publish-youtube/scripts/generate_youtube_metadata.py \
  --project-dir "./04_Project_Catalog/YEAR/<project_name>" \
  --mp4 "~/Movies/Exports/YEAR/<project_name>.mp4" \
  --thumb-mode preserve \
  --thumb-text "SAVED AT THE GATE" \
  --thumb-text-ua "ВРЯТОВАНИЙ БІЛЯ ВОРІТ" \
  --thumb-text-ru "СПАСЁН У ВОРОТ"
```
- **Thumbnail Modes (`--thumb-mode`) & Proven `4.8%` CTR Standard:**
  - **Home-Feed CTR Rule (Learned from `PGvbuUYT7uo` `4.8%` CTR / `500` views vs. `1PaVfyzaW9k` `0.9%` CTR):** YouTube's Home Feed (`Browse`) pushes `1.5K–2.2K+` impressions to new 55–64 cycling viewers when retention hits `42–50%`. Always default new ride films to **`composite_ai`** (or a tight close-up human/rider expression + 3–4 word curiosity hook + punchy stat pill like `646W | +47s`), and **avoid distant wide-angle bike/scenery frames** where the rider/bike becomes tiny on mobile screens!
  - `preserve` (default when a custom composite already exists): Keeps an existing custom/composite `thumbnail.jpg` in the project directory and automatically generates localized `thumbnail_ua.jpg` and `thumbnail_ru.jpg` if missing.
  - `composite_ai` (**`P0` Real-Identity, Exact-Kit & Zero-Headless-Crop Gate Enforced**): Resolves `--thumb-hero` / `Storyboard.md -> thumbnail.hero_image` (including automatic `.jpg <-> .HEIC` raw-folder lookup via `resolve_project_thumbnail_asset` + macOS `sips` decode, rejecting archival flashback kits as today's hero), `--thumb-prop` / `secondary_flashback_inset`, and `--thumb-backdrop` / `backdrop_clip` + `backdrop_sec`. **STRICT LAW:** Thumbnails MUST depict **real Alexander in the exact jersey/skinsuit, helmet, and bicycle captured in that ride's footage** (if a pure-POV ride has zero rider portrait, `composite_ai` strictly forbids synthesizing any human rider and renders a real landmark/road composition instead; headless torso/handlebar-thighs Polaroid crops are strictly banned). Every generated or uploaded `thumbnail*.jpg` is verified by Gemini 4 Carbon Vision (`assert_thumbnail_passes_qa`, cached by SHA-256 in `youtube_metadata.json -> thumbnail_qa_hashes`) before `thumbnails().set` can run. To replace a live thumbnail on an existing video ID without touching its localized title/description, run `upload_youtube_api.py --metadata <path> --set-thumbnail <VIDEO_ID> <thumbnail*.jpg>`.
  - `frame`: Extracts a clean 1920×1080 frame at `--thumb-sec` (use only as a fallback or backdrop input, not as a tiny wide-shot final thumbnail).

## Step 2: Upload to YouTube (`en_only`, `option_a`, or `option_b` — Default `unlisted`)
### Mode 1: Everyday Default (`option_a` or `en_only`)
1 clean 4K `EN` Master on YouTube (`unlisted` default, localized Titles/Descriptions, hash-cached `.srt` tracks, and `thumbnail.jpg`) + **when `option_a` is confirmed**, a fast **`1080p` `< 980 MB` Flickr-friendly `_RU.mp4`** (`PRESET_FLICKR_1080P_LANDSCAPE`, never rendering an unnecessary 4K `_RU.mp4`; if `en_only`, zero `_RU` render and zero Flickr upload):
```bash
./.venv/bin/python ./.agents/skills/publish-youtube/scripts/upload_youtube_api.py \
  --metadata "./04_Project_Catalog/YEAR/<project_name>/youtube_metadata.json" \
  --privacy unlisted
```
*(Idempotent on partial resume; to update metadata/captions/thumbnail on an already-uploaded video without re-uploading the MP4, add `--update-video-id <VIDEO_ID>`).*

### Mode 2: Special Movies Only — e.g. Director's Cuts & Milestone Films (`option_b` — Dual 4K YouTube, Flickr Dropped Entirely!)
Uploads the 4K **🌐 Russian-Language Edition** (`_RU.mp4`, with `thumbnail_ru.jpg`) and 4K **🇺🇸 English Master** (`thumbnail.jpg`) directly to **YouTube** (initially `unlisted`, with clickable cross-links and pinned language-switcher comment), and **drops Flickr entirely (`flickr_publishing: "skip"`)** so zero redundant Flickr transcodes or uploads run:
```bash
./.venv/bin/python ./.agents/skills/publish-youtube/scripts/upload_youtube_api.py \
  --metadata "./04_Project_Catalog/YEAR/<project_name>/youtube_metadata.json" \
  --privacy unlisted \
  --option-b
```
- **Staggered Dual-Public `18–24h` ~2× Reach Law & Drip Queue (`agvs-release-queue`):** Once the English 4K master is live as `public` and early direct viewers have seeded high-retention watches on `_RU.mp4`, queue or flip the 4K Russian edition (`_RU.mp4`) from `unlisted` to `public` **`18–24 hours` later** (`./.venv/bin/agvs-release-queue --queue-option-b-ru "+18h" --metadata ./04_Project_Catalog/YEAR/<project_name>/youtube_metadata.json`, or `--set-privacy <RU_VIDEO_ID> public` once `>= 12h` have elapsed). Flipping `unlisted -> public` sends **zero** duplicate push notifications to subscribers while tapping low-competition Russian-language 4K Browse/Suggested recommendations to nearly **2× total views**.

## Step 3: Social Promotion (Facebook & Beyond)
When `upload_youtube_api.py` finishes, it automatically prints the copy-ready Facebook post box to the console and saves the full formatted package with the live YouTube URL to:
`04_Project_Catalog/YEAR/<project_name>/facebook_promo.md`

To share on Facebook & Strava:
1. Open `facebook_promo.md`.
2. Copy the **Option 1 Post Text** (or **Option 4** for the *Mallorca Cycling* group) and paste directly into Facebook **without attaching separate photo files** so Facebook renders the full-width clickable 16:9 `YOUTUBE.COM` preview card from your composite thumbnail.
3. **Bidirectional Strava ↔ YouTube Automatic Cross-Linking (`agvs_core.strava_intel` + `agvs_core.youtube_pub`):**
   - **Direction 1 (`Strava -> Video & Promo` at Metadata Generation):** For every cycling/GPX project, `generate_youtube_metadata.py` automatically resolves `strava_activity_id` & `strava_url` (`https://www.strava.com/activities/<ID>`) via `resolve_project_strava_activity()` and embeds `🧡 Strava Ride & Telemetry: https://www.strava.com/activities/<ID>` into the YouTube description, Flickr description, and `facebook_promo.md` Options 1–3 (**placing the Strava URL ABOVE and ending the post on the YouTube URL at the cursor**, because Facebook's Lexical composer sets the active preview card to the **last** URL in a pasted multi-link block and puts earlier links behind the top-left **`⇄`** preview-switcher button!). Always remind the user that if Facebook ever shows `STRAVA.COM` instead of `YOUTUBE.COM`, tapping **`⇄`** (top-left of the preview image) switches straight to the 16:9 YouTube thumbnail card.
   - **Direction 2 (`YouTube -> Strava Title + Line 1` at YouTube Upload):** As soon as `upload_youtube_api.py` obtains the live `video_id`, `output_facebook_promo_after_publish()` automatically calls `prepend_youtube_link_to_strava()` (`PUT /api/v3/activities/{id}` using OAuth scope `activity:write`):
     1. Updates the Strava activity **`name`** to match the catchy YouTube video title (automatically stripping any trailing ` | <Region>` SEO tag via `clean_strava_title_from_video_title()` since Strava already shows city/state, and recording `strava_previous_title` in `youtube_metadata.json`).
     2. Idempotently prepends **`🎬 4K Video: https://youtu.be/<VIDEO_ID>`** as **Line 1** right above **Riduck** (`🙂 ...`, `🧀 Fat / 🍞 Carb`, `🕯️ Matches`) and **myWindsock** without touching existing lines!
   - Never put URLs in Strava comments (Strava strips/blocks them); if replying to a friend's comment, point them up to the activity description.

## Step 4: Automatic Post-Publish Export Cleanup (`agvs_core.export_cleanup`)
Once **both** YouTube and Flickr uploads are verified complete (or if `flickr_publishing: skip` is set in `Storyboard.md`), `upload_youtube_api.py` automatically deletes the rendered `.mp4` / `_RU.mp4` / `_1080p.mp4` files from `~/Movies/Exports/YEAR/` to keep SSD space clean while preserving `.fcproj`, `Storyboard.md`, `.srt` captions, and thumbnails in `04_Project_Catalog/YEAR/`. (If Flickr hasn't been uploaded yet, exports are kept until `/publish-flickr` finishes).
