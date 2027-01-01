---
name: publish-flickr
description: Uploads video editions (defaulting to Russian-voiced _RU.mp4 or English master) to Flickr via the Flickr API, sets localized Russian/English titles, descriptions, and geodata, adds to albums, and generates WhatsApp/family sharing links.
---

# Flickr Publishing (`/publish-flickr`)

## Purpose
Alexander shares Russian-voiced video editions (`_RU.mp4`) via his **Flickr feed (`apkom`)** and WhatsApp channels for family (including Nina's brother **Victor** in Russia and Alexander's sister **Natasha** in Sevastopol) and Institute classmates. *(Note: Never claim Flickr works "without VPN / without blocks" in generated messages or comments, as Victor confirmed Flickr is also blocked in Russia without VPN.)*

`/publish-flickr` automates uploading the 4K Russian-voiced video (`_RU.mp4`), sets date-prefixed titles with mile/km summaries, syncs GPS coordinates from `Storyboard.md`, assigns the upload to the target Flickr Album (e.g. `2026 Fall Mallorca Cycling`), and outputs a copy-ready WhatsApp sharing snippet.

---

## Key Studio Rules & Conventions

1. **Default Edition (`_RU.mp4`):** Unless overridden, `/publish-flickr` defaults to uploading `<project>_RU.mp4` (`--edition ru`). Lossless remuxing (`ffmpeg -c:v copy`) produces this file in `0.2s` with zero GPU overhead during `/build-timeline`.
2. **Date-Prefixed Russian Title Standard:** Titles follow Alexander's Lightroom/Flickr naming convention:
   `YYYY-MM-DD · <Russian Title> (<Miles> мили / <Kilometers> км)`
   *(e.g., `2026-10-27 · Вместо группы: выпечка в Буже и «VIP»-кофе (40.1 мили / 64.5 км)`)*.
3. **Clean Description Format:** Uses the Russian storyboard logline, stats, and bike notes without algorithmic hashtags or outbound links that trigger spam filters.
4. **Geolocation Sync:** Automatically reads GPS coordinates from `Storyboard.md` or GPX telemetry and sets photo/video latitude and longitude on Flickr (`flickr.photos.geo.setLocation`).
5. **Upfront Restricted-Audience Guardrail & `--privacy auto` Default (`agvs_core.flickr_pub`):**
   - `/publish-flickr` defaults to `--privacy auto`, resolving `flickr_privacy` (`"public"`, `"friends_family"`, `"family"`, `"private"`) directly from `Storyboard.md`, `timeline_spec.json`, and `youtube_metadata.json` (auto-resolving to `"friends_family"` [`is_public=0, is_friend=1, is_family=1, perm_comment=2, perm_addmeta=2`] whenever `"Family"`/`"Friends"` playlists, `audience_restricted: true`, or `privacy_status: "private"` are set) and **hard-blocking accidental `--privacy public` uploads on restricted projects** before uploading a single byte.
   - Waits up to `30 min` (`--wait-timeout-sec 1800`, polling both `flickr.photos.getInfo -> video.ready == 1, pending == 0` AND `flickr.photos.getSizes` for `>= 1` playable `media == "video"` stream) and verifies permissions + geo permissions (`flickr.photos.setPerms` & `flickr.photos.geo.setPerms`) before declaring a link playable. **STRICT HONESTY RULE:** Flickr server-side video transcoding on `10–25 min` films often takes `15–40 minutes` (`"This video is being processed"`). If `upload_flickr_api.py` prints `⏳ [FLICKR STILL PROCESSING — DO NOT SHARE YET]`, **NEVER** claim `video.ready == 1` or tell Alexander to `"Watch & Share Immediately"`! Explicitly tell him Flickr is still transcoding and to hold WhatsApp/family promotion until `--verify-ready` confirms playable streams (before cross-linking YouTube or deleting local exports).
6. **Zero-Plaintext 1Password & direnv Security:** API keys and OAuth tokens can be injected via environment variables:
   - `FLICKR_API_KEY`
   - `FLICKR_API_SECRET`
   - `FLICKR_OAUTH_TOKEN` (optional once authorized)
   - `FLICKR_OAUTH_TOKEN_SECRET` (optional once authorized)
   Fallback cached tokens are safely kept in `~/.config/antigravity_flickr/token.json` (outside the git repo).
7. **1 GiB Upload Ceiling, 4K-Preserving Smart Rate-Cap (`<= ~6m 30s` @ `>= 20 Mbps`), Adaptive `1080p` Fallback & Comma-Safe `curl` Upload (`agvs_core.flickr_pub`):** Flickr strictly enforces a 1 GiB (`1,073,741,824`-byte) video ceiling, and **4K UHD (`3840×2160`) is preferred whenever the movie fits `< 1 GiB` cleanly**. If `<project>_RU.mp4` exceeds 980 MB, `upload_flickr_api.py` (`plan_flickr_size_cap_transcode`) computes the duration-adaptive video bitrate to fit `< 950 MiB`: whenever that budget is **`>= 20.0 Mbps` (`<= ~390s` / `6m 30s`)** on a 4K source, it **preserves native `3840×2160` 4K UHD** via `h264_videotoolbox` (`-maxrate` bounded `< 1,015,000,000` bytes), stepping down to `1080p` (`<= 14 Mbps`, `< 930 MB`) **only** on longer `> ~6m 30s` films where `< 1 GiB` would drop 4K below `20 Mbps`. All uploads stream straight from disk via OAuth1-signed `/usr/bin/curl` through a temporary comma/semicolon/quote-free staging link (`_stage_curl_safe_upload_link`) so filenames containing commas (e.g. `Day8,9`) never trigger `curl: (26)` form-parser errors.

---

## One-Time Setup & Authorization

### Option A: 1Password Integration (Recommended)
Add your Flickr App credentials to your 1Password item (or `.envrc` via `op read`):
```bash
export FLICKR_API_KEY="<your_api_key>"
export FLICKR_API_SECRET="<your_api_secret>"
```

### Option B: Interactive Authorization Flow
Run the auth helper once to generate your OAuth tokens via your browser:
```bash
./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py \
  --project-dir "./04_Project_Catalog/YEAR/<project_name>" \
  --auth
```
Follow the URL printed in the terminal, approve access on Flickr, and paste the 9-digit verifier code. The script saves tokens to `~/.config/antigravity_flickr/oauth_token.json`.

---

## Usage

### 1. Standard Upload (Auto-Resolves `public` vs `friends_family` from Project Spec)
```bash
./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py \
  --project-dir "./04_Project_Catalog/2026/2026-10-27_Buger_coffee" \
  --edition ru \
  --album "2026 Fall Mallorca Cycling"
```

### 2. Explicit Friends & Family Upload (Personal / Restricted Movies)
```bash
./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py \
  --project-dir "./04_Project_Catalog/2026/2026-12-15_Mexico_Dental_Trip" \
  --edition ru \
  --album "2026 Palm Springs Winter Escape" \
  --privacy friends_family
```

### 2. English Master Upload
```bash
./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py \
  --project-dir "./04_Project_Catalog/2026/2026-10-27_Buger_coffee" \
  --edition en \
  --album "2026 Fall Mallorca Cycling" \
  --privacy public
```

### 3. Family-Only Upload
```bash
./.venv/bin/python .agents/skills/publish-flickr/scripts/upload_flickr_api.py \
  --project-dir "./04_Project_Catalog/2026/2026-10-27_Buger_coffee" \
  --edition ru \
  --privacy family
```

---

## Output & WhatsApp Delivery
When the upload finishes, the tool prints the live Flickr video URL and a copy-ready WhatsApp message:

```text
================================================================================
📲 COPY-READY WHATSAPP / CLASSMATES MESSAGE
================================================================================
Привет! Новое видео с осенней Майорки:
2026-10-27 · Вместо группы: выпечка в Буже и «VIP»-кофе (40.1 мили / 64.5 км)

Смотреть с русской озвучкой на Flickr:
https://www.flickr.com/photos/apkom/55635551068/
================================================================================
```

## Automatic Post-Publish Export Cleanup (`agvs_core.export_cleanup`)
Right after `upload_flickr_api.py` registers the Flickr URL and cross-links it on YouTube, it automatically invokes `cleanup_verified_project_exports()`. Whenever **both** YouTube and Flickr uploads are verified live, all temporary rendered `.mp4` / `_RU.mp4` / `_RU_1080p.mp4` files for that project in `~/Movies/Exports/YEAR/` are automatically deleted to reclaim SSD space (leaving `04_Project_Catalog/YEAR/<project>/` intact).
