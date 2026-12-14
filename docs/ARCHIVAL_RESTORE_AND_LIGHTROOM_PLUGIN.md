# Archival Photo Restoration, Warm Vintage Story Illustrations & Lightroom Classic Plugin (`agvs-restore` / `AGVSRestore.lrplugin`)

Comprehensive user guide and architectural reference for **AGVS Archival Photo Restoration & Visual Storytelling** ([`agvs_core/photo_restore.py`](../agvs_core/photo_restore.py), [`agvs_core/restore_cli.py`](../agvs_core/restore_cli.py), and [`lr_plugins/AGVSRestore.lrplugin/`](../lr_plugins/AGVSRestore.lrplugin/Info.lua)).

---

## 1. Overview & Four Core Capabilities

1. **Archival B&W / Faded Color Restoration & Period-Authentic 35mm Colorization (`restore_archival_photo`):**
   - Repairs physical scan defects (dust, silver-gelatin scratches, creases, Newton rings, chemical spots, halftone dots) while strictly locking facial bone structure, gaze, and original darkroom framing (`1975+` school scans, `1977+` B&W film era, `1980–1984` Institute classmates, and family archives).
   - Supports three restoration modes:
     - `restore_and_colorize`: Blemish repair + subtle, realistic analog 35mm film colorization.
     - `restore_only`: Pure monochrome silver-gelatin restoration without colorization.
     - `colorize_only`: Period-accurate colorization when physical scan cleanup was already performed.
2. **4K `16:9` Hero Flashback Outpainting (`outpaint_still_to_16x9`):**
   - Adapts `4:3`, `1:1`, or `9:16` vertical/ archival hero stills into full-bleed `3840x2160` (`16:9`) timeline frames by extending environmental context on the sides while keeping central faces and subjects 100% untouched.
3. **2.5D "Living Memory" Parallax Clips (`render_living_parallax_clip`):**
   - Renders subtle `4K 30fps` depth-layered motion clips (`<= 3%` camera drift + organic 35mm grain — **zero AI lip movement or synthetic facial animation**) for marquee historical moments.
4. **Warm Vintage Conceptual Story Illustrations (`generate_vintage_story_illustration`):**
   - Generates editorial cutaway/infographic story cards for narrated off-camera anecdotes (anchored to `#F2ECE1` Warm Mediterranean Parchment, `#231F1D` Deep Espresso ink, `#B83A2A` Postmark Crimson, and `#2D6A4F` Cartographic Forest Green) stamped with `AGVS ILLUSTRATED RECONSTRUCTION` and zero English-only paragraph text so `0.2s` lossless `universal_4k_remux` (`_RU.mp4`, `_UA.mp4`) stays 100% intact.

---

## 2. Model-Agnostic Architecture & Upgrading Models (`studio.conf`)

Nothing in output filenames, Lightroom catalog metadata keys, `Storyboard.md`, or `timeline_spec.json` hardcodes a specific model generation (`NB3`, `NB4`, etc.):

- **Central Configuration ([`studio.conf`](../studio.conf)):**
  ```json
  {
    "models": {
      "image_restore": "gemini-nano-banana-3"
    }
  }
  ```
- **Resolution Order (`agvs_core.config.get_image_restore_model_id`):**
  1. `$AGVS_IMAGE_MODEL_ID` environment variable override (if set)
  2. `studio.conf` $\rightarrow$ `"models.image_restore"`
  3. Built-in fallback (`DEFAULT_IMAGE_RESTORE_MODEL_ID`)
- **Automatic Cache Namespacing & Provenance:**
  - Content-addressed SHA-256 disk cache (`~/Movies/Cache_And_Previews/nb3_assets/` or `<project>/.cache/nb3/`) hashes `model_id | source_sha256 | mode | normalized_prompt | aspect_ratio | resolution`.
  - Embedded EXIF `Software` and `XMP:CreatorTool` dynamically record `"AGVS Restore (<active_model_id>)"` (e.g., `"AGVS Restore (gemini-nano-banana-3)"`), so you always know which model generation produced any historical `-NN.jpg` derivative.
  - When a future model generation ships, updating `"image_restore"` in `studio.conf` upgrades both the CLI (`/restore-photos`) and Lightroom Classic (`AGVSRestore.lrplugin`) immediately with zero code or preset edits.

---

## 3. Exact Aspect-Ratio Preservation (Zero Face Stretch on Arbitrary Scans)

Archival darkroom prints and flatbed scans rarely match standard camera aspect ratios (e.g., `855x912` = `0.9375`, `777x1020` = `0.7618`, `703x908` = `0.7742`). Sending a non-standard scan with a rounded `aspect_ratio` (`"1:1"` or `"3:4"`) causes generative image models to squash or stretch faces horizontally/vertically.

**How `agvs_core` Guarantees `0.00%` Geometric Distortion:**
1. **`select_enclosing_aspect_grid` & `pad_image_for_exact_aspect`:** Computes the tightest exact rational grid (`1:1`, `4:3`, `3:4`, `3:2`, `2:3`, `16:9`, `9:16`) that strictly encloses `(src_w, src_h)` with zero cropping, padding the outer margin with a blurred edge reflection.
2. **Optical Registration Prompt & Thinking Level:** Calls the image model at that exact rational `aspect_ratio` (defaulting to `thinking_level="minimal"` in Lightroom for strict optical pixel lock, while remaining distortion-free even at `"medium"` and `"high"`).
3. **`unpad_restored_image`:** Fractionally crops away the temporary outer padding and resizes back to the exact integer target dimensions (`match_source`, `2K`, or `4K`).

---

## 4. Photoshop-Compatible File Naming, Metadata & Lineage

### 4.1 Generic Sequential Naming (`<OrigStem>-NN.<ext>`)
- Restored, colorized, and outpainted derivatives follow Adobe Photoshop's generic sequential pattern:
  - `76xx-03.jpg` $\rightarrow$ `76xx-03-01.jpg` (next attempt: `76xx-03-02.jpg`)
  - If `76xx-05-48.jpg` already exists in the folder, the next attempt automatically allocates `76xx-05-49.jpg`.
- **Why sequential files instead of overwriting `-01.jpg` in place:** Overwriting an already-imported catalog file on disk behind Lightroom's back triggers `Metadata Status: Conflict detected`. Allocating the next `-NN` slot ensures `Metadata Status: Up to date` on every run and lets you compare attempts side-by-side in a stack.
- **2nd-Generation Lineage (`resolve_root_original_source`):** Running another pass on `76xx-03-01.jpg` automatically reads `XMP-xmpMM:PreservedFileName` (or stack root) to trace back to `76xx-03.jpg`, naming the new output `76xx-03-02.jpg` (never `76xx-03-01-01.jpg`).

### 4.2 Full EXIF, IPTC & Catalog Metadata Preservation
Both `exiftool` (with `-charset iptc=UTF8 -CodedCharacterSet=UTF8` for Cyrillic captions like `Март 1975г`) and `RestoreMenuItem.lua` (`LrPhoto:setRawMetadata`) preserve:
- **Capture Timestamp:** `DateTimeOriginal` / `CreateDate` (e.g., `1975-03-07 21:41:09`).
- **Restoration Timestamp:** `EXIF:ModifyDate` (**Date Time** in Lightroom's EXIF panel) and `XMP:ModifyDate` set to the exact local time the restoration was performed, plus custom catalog field **`Restored Date/Time`** (`agvsRestoredAt`).
- **Original Filename Lineage:**
  - Embedded standard Adobe XMP tag `XMP-xmpMM:PreservedFileName = "76xx-03.jpg"`.
  - Custom searchable Lightroom catalog field **`Original Source File`** (`agvsOriginalFilename = "76xx-03.jpg"`).
- **Descriptive & Catalog Fields:** `Caption`, `Title`, `Headline`, `Creator`, `Copyright`, `Rating` (stars), `Pick` flag (`pickStatus`), color `Label` (ignoring default `"gray"`/`"grey"` and `"stack"`), `GPS` coordinates & altitude, IPTC `Location`/`City`/`State`/`Country`, Accessibility alt-text, active regular `LrCollection` memberships, and all `Keywords` (including Face/Person hierarchy keywords, while **strictly excluding `_AGVS_Stacked_Original`** from restored outputs).

> **Note on Lightroom's Built-In `Original Filename` vs `Original Source File`:**
> In Lightroom's built-in `EXIF and IPTC` view, Adobe's `Original Filename` row (`com.adobe.originalFilename.ifDiffers`) ignores `XMP-xmpMM:PreservedFileName` and only displays internal SQLite `AgLibraryFile.originalFilename` when a photo was cloned via built-in `Photo -> Edit In Photoshop` or renamed via `F2`. Because Adobe's public Lua SDK (`catalog:addPhoto()`) initializes `AgLibraryFile.originalFilename` to the imported filename (`76xx-03-01.jpg`), `AGVSRestore.lrplugin` provides the **`EXIF and IPTC (AGVS)`** Metadata panel preset ([`Tagset.lua`](../lr_plugins/AGVSRestore.lrplugin/Tagset.lua)), which places **`Original Source File`** right at the top beneath `File Name` and `Original Filename`.

---

## 5. Native Adobe Lightroom Classic Plugin (`AGVSRestore.lrplugin`)

### 5.1 Installation & macOS Keychain Setup
Because Lightroom Classic is normally launched from Finder/Dock (which does not inherit shell `$GEMINI_API_KEY` exports from `.envrc` / 1Password), run these two commands once from an authenticated Studio terminal:

```bash
# 1. Copies AGVSRestore.lrplugin into ~/Library/Application Support/Adobe/Lightroom/Modules/
#    (real local APFS copy so Google Drive FileProvider never interferes with Lightroom's C++ AgToolkit cache)
#    and writes ~/.config/antigravity_studio/lr_plugin_bridge.json (chmod 0600)
./.venv/bin/agvs-restore install-lr-plugin

# 2. Stores GEMINI_API_KEY in macOS login Keychain under service 'AGVS_GEMINI_API_KEY'
./.venv/bin/agvs-restore store-key

# 3. Verify active model, Keychain key, SDK, exiftool, ffmpeg, and plugin path
./.venv/bin/agvs-restore doctor
```

> **Re-installing After Editing `.lua` Files in Repo:**
> Whenever you modify files under `lr_plugins/AGVSRestore.lrplugin/`, re-run `./.venv/bin/agvs-restore install-lr-plugin`. If only existing `.lua` scripts changed, click **Reload Plug-in** in `File -> Plug-in Manager`; if brand-new `.lua` files were added to the bundle, quit and relaunch Lightroom Classic once so `AgToolkit` indexes the new filenames.

### 5.2 Using the Plugin in Lightroom Classic
1. Select 1 or more archival scans in **Library** or **Develop**.
2. Open **`File -> Plug-in Extras -> AGVS Restore & Colorize...`**.
3. Choose:
   - **Operation:** `Restore + Colorize (35mm Film)` | `Restore Only (Keep B&W)` | `Colorize Only` | `Outpaint to 16:9 4K Video Frame`
   - **Era / Context Hint:** e.g., `"1975 school friends"` or `"1982 university classmates"`
   - **Candidates:** `1`, `2`, or `3` variations
   - **Output Format & Resolution (Smart `1K / 2K / 4K` API Cost Tiering):**
     - `Match Source Scan (Smart 1K / 2K / 4K API Tier)` *(default)*: Preserves exact `1:1` scan pixel dimensions while automatically billing the cheapest sufficient API tier (`1K` for scans `<= 1280px`, `2K` for `1281..2560px`, and `4K` only above `2560px`).
     - `Match Source Scan — Cap API at 2K (Best Print Cost/Quality)`: Preserves exact `1:1` pixel dimensions on disk while strictly capping API billing at `2K` even on high-DPI `3000–4800px` flatbed scans of soft paper prints.
     - `1K Economy (1024px long edge)`, `2K Proportional (2048px)`, or `4K Master (3840px)`.
   - **Face & Detail Fidelity:**
     - `Strict Optical Lock — Best Face & Proportion Fidelity (Default)` (`thinking_level="minimal"` — lowest thinking token cost and strictest facial identity preservation)
     - `Balanced Reconstruction` (`thinking_level="medium"`)
     - `Deep Damage Repair` (`thinking_level="high"`)
   - **50%-Off Gemini Batch API (`[ ] Use Gemini Batch API — 50% token discount`):**
     - Submits multi-photo selections asynchronously via Google's Gemini Batch API (`client.batches.create` + JSONL Files API upload) at **50% off** standard token pricing (~2–10 min parallel turnaround).
     - Preserves same-folder / same-person wardrobe color continuity by running unanchored seed photos first (interactively when `<= 3` anchors, or as Wave 1 Batch API when `>= 4` anchors) before submitting all remaining photos in parallel with their colorized references, updating Lightroom's top-left progress bar live and supporting clean `×` cancellation (`client.batches.cancel`).
   - **Stacking & Smart-Folder Options:**
     - `Stack restored photo ON TOP of original` (enabled by default; always anchors above the current Top-of-Stack so `-02` lands at Position `#1` above `-01` and the raw scan)
     - `Copy Rating, Pick, Caption, GPS, Keywords & Collections` (enabled by default)
     - `Hide original from Smart Folders (Label="stack" + _AGVS_Stacked_Original)` (enabled by default)
4. Switch the right-hand Metadata panel `Preset` dropdown once to **`EXIF and IPTC (AGVS)`** to see **`Original Source File`** right under `File Name`.

### 5.2b Batch-Processing an Entire Year (`1975`, `1976`, `1980`..`1985`) — Skipping Existing Clones
Lightroom's built-in Library Filter has no native *"Unstacked / No Photoshop Clone"* rule, so `AGVSRestore.lrplugin` builds smart unprocessed-original detection right into **`AGVS Restore & Colorize...`**:

1. Click a parent year folder in the Folders panel (e.g. **`1975`**, with `Library -> Show Photos in Subfolders` enabled) and press **`Cmd+A`** in Grid view (`G`).
2. Open **`File -> Plug-in Extras -> AGVS Restore & Colorize...`**:
   - The dialog automatically scans all selected photos, their folder stacks, `XMP:PreservedFileName`, `_AGVS_Restored` / `_AGVS_Stacked_Original`, `Label="stack"`, and sibling `<Stem>-NN` / `-Edit` files on disk, showing:
     `Batch Selection: 46 selected — 21 unprocessed originals, 25 already have restored/PS clones`.
   - **Direct Batch Run:** Leave **`[x] Skip photos that already have a restored or Photoshop clone`** checked and click **`Restore Photos (21 new)`** to process *only* the untouched scans (skipping both AGVS stacks and legacy Photoshop `-NN` / `-Edit` clones).
   - **Visual Grid Preview First:** Click **`Select 21 Unprocessed in Grid`** (bottom-left button) to close the dialog and highlight *only* the unprocessed originals directly in Lightroom's Library Grid — handy if you want to `Cmd+Click` to deselect any test/throwaway frames before running the batch.

### 5.2c Same-Folder & Person-Tag Wardrobe Color Continuity (`--reference-image`)
On panchromatic 1970s/1980s B&W film, dark blue denim and rust-brown corduroy have nearly identical grayscale luminance, so isolated single-image calls can assign different clothing colors to the same person across frames of a single outing.

With **`[x] Match clothing & scene colors across same-folder / same-person photos`** enabled (default):
- **Scoped Strictly Per Folder:** References are drawn only from the same `LrFolder` (`lrFolder:getPhotos(false)`), so March field-trip coats never bleed into June beach folders.
- **Inverse-Frequency Person/Face Keyword Matching:** Keywords shared with existing top-of-stack colorized photos in that folder are weighted by `10.0 / folderKeywordFrequency`, so specific Person/Face tags (e.g. `Виктория Дрозд` on `3/16` photos) automatically outrank folder-wide event tags (`School_39` on `16/16` photos) by `> 5x`.
- **Rolling Batch Memory, Re-Run Poison Protection & Custom Garment Swatch Picker:** During a batch run, each newly colorized output immediately joins the folder's continuity pool for subsequent frames, while any stacks selected to be **re-processed** in the current batch automatically exclude their superseded old `-NN` derivatives from the continuity pool (so re-doing a folder with a corrected `Era / Subject Hint` never inherits old wrong colors). You can also pick an explicit external **`Color Reference Image:`** (`Choose...` / `Clear` in `AGVS Restore & Colorize...`) to anchor historically exact uniform or garment colors while keeping distinct uniforms on other people separate:
  - **Soviet Navy (`ВМФ СССР`) Officer Parade/Service Uniforms (e.g. Peter Komlik's 25-year Sevastopol shore naval service, `1988/05-Sevastopol/8805-21..30.jpg`):** Pure achromatic **jet-black** wool double-breasted tunic & trousers (**never** Western dark navy blue!) with warm metallic **gold** shoulder boards (`погоны`), **gold** collar anchor/oak-leaf embroidery, and **gold** buttons — swatch stored at `03_Style_Presets/assets/uniform_refs/soviet_vmf_black_officer_tunic_ref.jpg`.
  - **Late-USSR / 1992 Ukrainian `ОВК` Ground Forces (`M69/M88`):** Single-breasted officer parade dress tunics (white shirt + golden belt) = **sea-wave teal-green (`цвет морской волны`)**; everyday service & enlisted (`рядовые`) = **olive-khaki (`защитный оливковый`)**.

### 5.3 Published Smart Folders & Top-of-Stack Hygiene
Lightroom Classic's Smart Collection / Published Smart Folder engine has **no native `Stack Position == 1` rule**. To ensure only the best top-of-stack restored version publishes to `Best-Pics`, `Last-Year`, or event Smart Folders (while keeping raw scans safely stacked underneath in the folder):

1. Every restored primary photo (`Position #1`) has `Label` cleared (or preserves a real color label), carries `_AGVS_Restored` (`includeOnExport = false`), **never** carries `_AGVS_Stacked_Original`, and sets `AGVS Stack Role = Top of Stack / Standalone`.
2. Every underlying stack member (`Position 2..N`: original B&W scan + older `-01` attempts) automatically receives:
   - `Label = "stack"` (matching Alexander's existing `Label Text [is not] stack` rule in Published Smart Folders!)
   - Hidden non-exporting keyword `_AGVS_Stacked_Original` (`Keywords [aren't] _AGVS_Stacked_Original`)
   - Custom plugin metadata `AGVS Stack Role = Underneath Stack (Hidden)`
3. **1-Click Retroactive Stack Sync (`File -> Plug-in Extras -> AGVS Sync Top-of-Stack for Smart Folders`):**
   - Select all photos in any folder (`Cmd+A`) and run **`AGVS Sync Top-of-Stack for Smart Folders`**. If you manually promoted candidate `-02` to the top of a stack (`S` / *Move to Top of Stack*), this command automatically clears `"stack"` from the new top photo, hides all `Position 2..N` photos underneath, and backfills missing `Original Source File` metadata on existing `-NN` derivatives.

---

## 6. CLI Reference (`agvs-restore`)

```bash
# Single photo or full folder batch restoration (automatically skips existing <Stem>-NN derivatives)
./.venv/bin/agvs-restore restore \
  --input "/path/to/photo_or_folder" \
  --mode restore_and_colorize \
  --era-hint "1980s university classmates" \
  --resolution match_source \
  --thinking-level minimal

# Bulk folder restoration at 50% token cost discount via Gemini Batch API + 2K API billing cap
./.venv/bin/agvs-restore restore \
  --input "/path/to/1985_folder" \
  --mode restore_and_colorize \
  --resolution match_source_2k_cap \
  --thinking-level minimal \
  --batch-api

# Monochrome B&W physical scratch/dust restoration only
./.venv/bin/agvs-restore restore --input "/path/to/scan.jpg" --mode restore_only

# 4K 16:9 hero outpainting (3840x2160)
./.venv/bin/agvs-restore restore --input "/path/to/still.jpg" --mode outpaint_16x9

# 2.5D Living Memory parallax MP4 clip (4K 30fps)
./.venv/bin/agvs-restore restore --input "/path/to/still.jpg" --mode living_parallax --duration 4.5

# Audition 2-3 Warm Vintage conceptual story illustrations into <project>/.proxies/ai_candidates/
./.venv/bin/agvs-restore illustrate \
  --project-dir "~/Movies/2026/2026-10-15_Mallorca_Ride" \
  --prompt "Forgotten cycling wind vest in overhead airplane bin, cutaway cabin illustration" \
  --candidates 2
```

---

## 7. Declarative AGVS v3.0 Timeline Integration (`timeline_spec.json`)

Inside any photo/still cut in `timeline_spec.json` (`agvs_core/schemas/timeline.py` $\rightarrow$ `TimelineCut`):

```json
{
  "file": "archival/76xx-03.jpg",
  "dur": 4.5,
  "archival_treatment": "memory_dissolve",
  "era_hint": "March 1975 school friends",
  "outpaint_16x9": false
}
```

### Supported `archival_treatment` Modes
| Mode | Behavior in `agvs_core/timeline_builder.py` |
| :--- | :--- |
| `"none"` *(default)* | Uses the image as-is with standard 2-axis Ken Burns motion. |
| `"memory_dissolve"` | **Signature AGVS Archival Reveal:** Automatically discovers an existing Lightroom/Photoshop `<Stem>-NN.jpg`/`.tif` sibling on disk with **zero** API calls (or generates/caches one on demand if none exists). Places the original B&W scan for the first `~30%` (`1.0s–1.3s`), cross-dissolves (`1.0s`) into the restored color photo for the remaining `~70%`, applies continuous unified Ken Burns motion across both segments, and aligns an optional whisper-soft analog shutter/projector SFX on `A3` (`-26 dB`, strictly muted whenever `A1`/`A4` speech overlaps). |
| `"restored_color"` | Uses the restored + colorized derivative directly (`<Stem>-NN.jpg` sibling if already restored in Lightroom, else cached restoration). |
| `"restored_bw"` | Uses the scratch/dust-cleaned monochrome B&W derivative (`restore_only`). |
| `"living_parallax"` | Renders/reuses a `4K 30fps` 2.5D depth-parallax `.mp4` clip (`<= 3%` camera drift + 35mm film grain) matching `dur`. |

### Additional Cut Knobs
- **`"outpaint_16x9": true`**: Outpaints non-`16:9` stills (`4:3`, `1:1`, `9:16`) to full-screen `3840x2160` (`16:9`) instead of using the 62% blurred-backdrop PiP card.
- **`"era_hint": "..."`**: Period/context prompt hint (validated by `assert_no_private_residence_pii` so permanent home PII can never leak into prompts).
- **`"conceptual_illustration"`**:
  ```json
  {
    "dur": 4.5,
    "conceptual_illustration": {
      "prompt": "Cutaway diagram of Reynolds carbon rim brake pad lying by an iron gate",
      "era_or_style": "Mediterranean travel notebook ink & wash",
      "stamp_label": "AGVS ILLUSTRATED RECONSTRUCTION",
      "thinking_level": "medium"
    }
  }
  ```

---

## 8. File Map & Automated Regression Suite

| File | Purpose |
| :--- | :--- |
| [`studio.conf`](../studio.conf) | Central `"models": {"image_restore": "..."}` configuration. |
| [`agvs_core/photo_restore.py`](../agvs_core/photo_restore.py) | Core restoration, exact aspect-grid padding/unpadding, multi-photo wardrobe reference conditioning, `16:9` outpainting, 2.5D parallax, Warm Vintage illustrations, SHA-256 caching, and `exiftool` metadata lineage. |
| [`agvs_core/restore_cli.py`](../agvs_core/restore_cli.py) | `agvs-restore` CLI (`restore`, `illustrate`, `install-lr-plugin`, `store-key`, `doctor`). |
| [`agvs_core/vintage_cards.py`](../agvs_core/vintage_cards.py) | `apply_illustrated_reconstruction_stamp` & `apply_archive_badge_stamp` (Cyrillic/Latin safe). |
| [`agvs_core/schemas/timeline.py`](../agvs_core/schemas/timeline.py) & [`agvs_core/timeline_builder.py`](../agvs_core/timeline_builder.py) | Pydantic v2 `ArchivalTreatment` & `ConceptualIllustrationSpec` + `memory_dissolve` timeline builder. |
| [`lr_plugins/AGVSRestore.lrplugin/`](../lr_plugins/AGVSRestore.lrplugin/Info.lua) | Native Lightroom Classic Lua plugin (`Info.lua`, `BridgeUtils.lua`, `MetadataDefinition.lua`, `Tagset.lua`, `RestoreDialog.lua`, `RestoreMenuItem.lua`, `SyncStackMenuItem.lua`, `PluginInfoProvider.lua`). |
| [`.agents/skills/restore-photos/`](../.agents/skills/restore-photos/SKILL.md) | `/restore-photos` slash-command skill & `<= 40`-line CLI shim (`run_photo_restore.py`). |
| [`tests/test_photo_restore.py`](../tests/test_photo_restore.py) | Offline deterministic regression tests (cache hashing, multi-photo wardrobe reference isolation, `thinking_level="low"` rejection, non-standard scan fiducial `0%` stretch verification, `<Stem>-NN` 2nd-gen `PreservedFileName` lineage, `memory_dissolve` timeline expansion, `luac -p` syntax & zero-hardcoded-path/secret/model-filename audit). |
