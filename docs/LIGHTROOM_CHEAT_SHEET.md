# Lightroom Classic + AGVS Quick-Reference Cheat Sheet

Bookmarkable 1-page reference for organizing **People / Face Tags** on archival scans, reviewing **Stage 0.5 movie stills**, and managing **restored B&W stacks** in Adobe Lightroom Classic with Antigravity Video Studio (`AGVS`).

---

## 1. Fast People & Face-Tagging Workflow (Pre-People Archival Scans)

Photos imported years ago (before Adobe added **People View**) often have **no face bounding boxes** (`AgLibraryFace`) or carry **plain text keywords** (`keywordType = None`) instead of real **Person keywords** (`keywordType = "person"`). If you later tag the same person in People View, Lightroom creates a *second* `person`-type keyword with the same name—splitting that person's photos across two separate tags!

### Step A — Scope People View (`O`) to One Folder or Smart Collection at a Time
Never turn on catalog-wide face indexing across 30,000+ photos at once—it floods *Unnamed People* with strangers from street/race crowds. Instead:
1. Click **one specific folder** (e.g., `1981`, `1982`, `1984/12`) or **Smart Collection** (e.g., `Institute-40`, `School_39`) in the left **Library** panel.
2. Press **`O`** (opens **People View** scoped *strictly* to that folder/collection!).
3. Lightroom clusters matching faces under **Unnamed People**:
   - **Batch-confirm a cluster in 1 click:** Click the first thumbnail of a classmate, **Shift-click** the last matching thumbnail in that cluster, type/confirm their name once, and hit `Return`.
   - Press **`G`** anytime to return to standard Library Grid View.

### Step B — Fix Legacy "Plain Keyword" vs. "Person Keyword" Splits
1. **If a person ONLY has an old plain keyword** (no person icon next to their name in the right-hand **Keyword List**):
   - Right-click that keyword in **Keyword List** $\rightarrow$ **"Convert Keyword Tags to Person Keywords"**. All existing photos immediately appear in People View.
2. **If a person ALREADY split into two entries** (e.g., `165` old photos on plain `Nina Komlik` + `10` newer face-boxed photos on `person`-type `Nina Komlik`):
   - **Do NOT delete the `person` tag manually** (deleting a `person` tag erases its face bounding boxes!).
   - Open an Antigravity chat in this workspace and run **`/lr-organize`** — AGVS runs a `<1s` read-only SQLite audit (`audit_lr_keywords.py`), finds every split plain-vs-`person` pair, and safely consolidates all photos onto the canonical hierarchical Person tag via the live `lightroom` MCP without losing a single face box.
3. **One-Time Hierarchy Setting (Keep Root Clean):**
   - Right-click your top-level `People` (or `Friends`) container keyword in **Keyword List** $\rightarrow$ check **"Put New Person Keywords Inside This Keyword"** so new names typed in People View never clutter the root level.

### Step C — 1-Second Stack Sync (`Original Scan ↔ _AGVS_Restored`) & AI Assist
- Restored/colorized `<Stem>-NN.jpg` photos sit at the top of a collapsed stack above the original B&W scan (`_AGVS_Stacked_Original`). Sometimes the original B&W scan has legacy person tags while the new `-NN.jpg` top-of-stack doesn't (or vice versa).
- **Ask Antigravity in chat:** *"Sync person keywords across all `_AGVS_Restored` stacks in `Institute`"* — the agent reads `.lrcat` stacks in `<1s` and batch-propagates missing person keywords across every stack member via `lightroom` MCP `set_keywords`.
- **Unknown classmate lookup:** Point Antigravity at 1–2 confirmed reference frames (e.g., `LR: Image027-70.jpg` or `LR: 8105-16-89.jpg`) and ask it to inspect untagged `1980–1985` frames and propose person tags for your approval.

---

## 2. Stage 0.5 Movie Still Curation (`agvs-hygiene import-stills`)

Before `/build-timeline` renders final movie stills (importing **all** camera stills—iPhone `.HEIC`/RAW, dedicated-camera `.JPG`s, **and all BleeqUP Rover `.JPG`s**—so you decide what stays in Lightroom):

1. **Where Fresh Movie Stills Land:**
   - Look under **Collections $\blacktriangleright$ `AGVS` $\blacktriangleright$ `Last Import — To Review`** (auto-cleared on each new import batch; `Catalog ▸ Previous Import` is bypassed by Lightroom's Lua SDK).
   - Movie-selected stills carry a **`Green` Color Label** and are tagged under **`AGVS ▸ Movies ▸ <project_name>`**; flags (`P` / `X`) are left untouched (`U`) for your culling.
2. **Permanently Delete Rejects Straight From the Collection (`⌘⌥⇧⌫`):**
   - Plain `Delete` (`⌫`) inside a Collection only removes the photo from the collection!
   - Press **`Cmd + Opt + Shift + Delete` (`⌘⌥⇧⌫`)** (*"Splat-Delete"*) to immediately delete selected rejects from **both Lightroom Catalog and disk (macOS Trash)** in one keystroke—recorded permanently in `00_Archive_Indexes/lightroom_imported_stills_ledger.json` so deleted shots are never re-imported.
3. **5-Second Rover `HDR: ON` Shaded-Asphalt Fix & Zero Double-Grading (`lr_curated/`):**
   - In split lighting (bright desert sky above + mountain-shaded street below), warming global Temp/Tint rescues trees/walls **but turns blue `12,000 K` asphalt lavender-purple** and shifts bright skies neon cyan. Fix in 5 seconds: press **`M` (Linear Gradient)**, drag up from the bottom edge over the shaded road, and dial **Saturation `-65..-80`** + **Exposure `-0.8..-1.2 EV`** (plus optionally pull `HSL ▸ Aqua/Cyan Saturation -25` in the sky)—and when intercutting with a wide DJI video shot of the same spot, **crop `2–3×` tighter onto the subject** (or use a `V2` `editorial_print`/`polaroid` card) so the cut never acts like a wide sensor A/B test.
   - `/build-timeline` exports your developed stills via `lightroom` MCP `export_photos` into `<raw_dir>/lr_curated/` and **skips FilmCraft's automatic `bleequp_rover` LUT** so your Lightroom grade renders 1:1 with zero double-grading.

---

## 3. Archival B&W Restoration & Smart-Collection Stacks (`AGVSRestore.lrplugin`)

- **Inside Lightroom Classic:** Select 1+ archival scans $\rightarrow$ **`File ▸ Plug-in Extras ▸ AGVS Restore & Colorize...`** (writes `<Stem>-01.jpg` next to the original, preserving exact native aspect ratio and auto-stacking on top).
- **Keep Smart Collections Clean:** Run **`File ▸ Plug-in Extras ▸ AGVS Sync Top-of-Stack for Smart Folders`** so Smart Collections filtering out `_AGVS_Stacked_Original` show only the crisp restored top photo instead of duplicates.
- **CLI Equivalent:** `./.venv/bin/agvs-restore restore <photo_path> [--mode colorize|bw_polish]` (or `/restore-photos` in chat).

---

## 4. Essential Shortcuts & Slash Commands

| Action | Shortcut / Command | Notes |
| :--- | :--- | :--- |
| **People View (Face Clustering)** | **`O`** *(in Library)* | Select a specific folder / Smart Collection **first** so clustering stays scoped |
| **Library Grid / Loupe / Develop** | **`G`** / **`E`** / **`D`** | Standard Lightroom module switches |
| **Draw Manual Face Box** | **`Shift + O`** *(in Loupe `E`)* | Draw a face region manually when a side-profile wasn't auto-detected |
| **Splat-Delete From Collection + Disk** | **`Cmd + Opt + Shift + Delete` (`⌘⌥⇧⌫`)** | Deletes from Catalog + macOS Trash directly inside any Collection |
| **Audit & Merge Duplicate/Split Keywords** | **`/lr-organize`** *(in Antigravity chat)* | Read-only `.lrcat` audit + safe `lightroom` MCP batch consolidation |
| **Stage Movie Stills Into Lightroom** | `./.venv/bin/agvs-hygiene import-stills --project <dir> --open-lr` | Populates `Collections ▸ AGVS ▸ Last Import — To Review` |
| **Restore / Colorize Archival Scans** | **`/restore-photos`** *(or LR `Plug-in Extras`)* | Aspect-ratio-locked `<Stem>-NN.jpg` + `_AGVS_Restored` stack |
