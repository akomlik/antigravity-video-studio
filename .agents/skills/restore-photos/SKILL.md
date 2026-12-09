---
name: restore-photos
description: Restores and colorizes archival B&W/color scans, outpaints 4:3/1:1/9:16 stills to 4K 16:9 hero frames, renders 2.5D Living Memory parallax clips, auditions Warm Vintage conceptual story illustrations, and manages the native Lightroom Classic AGVSRestore.lrplugin via Nano Banana 3 (agvs-nb3).
---

# Archival Photo Restoration, 4K Outpainting & Warm Vintage Story Illustrations (`/restore-photos`)

## Purpose
Use this skill whenever Alexander wants to:
1. Restore physical scan blemishes (dust, scratches, Newton rings, creases, halftone dots) and/or apply period-authentic 35mm film colorization to archival B&W photos (`1977+` film era, `1980–1984` Institute classmates, reunion slideshows).
2. Outpaint `4:3`, `1:1`, or `9:16` stills into full-bleed `16:9` 4K (`3840x2160`) video hero frames without cropping or altering faces.
3. Audition 2–3 **AGVS Warm Vintage Editorial Illustrations / Cutaway Infographics** for narrated off-camera story beats (`AGVS ILLUSTRATED RECONSTRUCTION`) without burning English-only paragraphs into pixels (preserving `0.2s` lossless `universal_4k_remux`).
4. Install, verify, or configure the native Adobe Lightroom Classic plugin (`AGVSRestore.lrplugin`) and macOS Keychain API authentication (`agvs-nb3 store-key`).

## Core Commands (`agvs-nb3` / `run_nb3_assets.py`)

### 1. One-Time Lightroom Classic Plugin & macOS Keychain Setup
```bash
./.venv/bin/agvs-nb3 install-lr-plugin
./.venv/bin/agvs-nb3 store-key
./.venv/bin/agvs-nb3 doctor
```
- `install-lr-plugin` symlinks `lr_plugins/AGVSRestore.lrplugin` into `~/Library/Application Support/Adobe/Lightroom/Modules/AGVSRestore.lrplugin`, clears quarantine xattrs, and writes `~/.config/antigravity_studio/lr_plugin_bridge.json`.
- `store-key` saves `GEMINI_API_KEY` into macOS Keychain (`AGVS_GEMINI_API_KEY`) so Finder/Dock-launched Lightroom Classic authenticates cleanly.

### 2. Archival Photo Restoration, Colorization & 16:9 Outpainting
```bash
# Restore + period-authentic 35mm colorize (single photo or whole folder)
./.venv/bin/agvs-nb3 restore \
  --input "<photo_or_folder>" \
  --mode restore_and_colorize \
  --era-hint "1980s university classmates, natural 35mm film tones" \
  --candidates 1 \
  --resolution 4K

# Restore physical scratches/dust ONLY while preserving original monochrome B&W
./.venv/bin/agvs-nb3 restore --input "<photo>" --mode restore_only

# Outpaint 4:3 / 9:16 hero still to 16:9 4K (3840x2160)
./.venv/bin/agvs-nb3 restore --input "<photo>" --mode outpaint_16x9
```
> **Note:** Never pass `--thinking-level low` to `gemini-nano-banana-3` (supported values: `minimal`, `medium`, `high`).

### 3. Audition Warm Vintage Conceptual Story Illustrations
```bash
./.venv/bin/agvs-nb3 illustrate \
  --project-dir "<project_folder>" \
  --prompt "Forgotten cycling jacket left in an overhead airliner bin before landing in Palma, cutaway cabin diagram" \
  --candidates 2
```
Saves `3840x2160` candidates stamped with `AGVS ILLUSTRATED RECONSTRUCTION` into `<project_folder>/.proxies/nb3_candidates/`.

### 4. Declarative `timeline_spec.json` Cut Fields
Inside any cut of `timeline_spec.json`:
- `"archival_treatment"`: `"none"` | `"memory_dissolve"` | `"restored_color"` | `"restored_bw"` | `"living_parallax"`
  - `"memory_dissolve"` automatically detects existing Lightroom `<stem>_NB3_Color.jpg`/`.tif` siblings with **zero** API calls, holds original B&W for `~30%` (`1.0s–1.3s`), cross-dissolves (`1.0s`) into restored color, and applies unified Ken Burns motion on V1.
- `"outpaint_16x9": true`: renders full-bleed `3840x2160` outpainted frame instead of 62% blurred-pillarbox PiP.
- `"nb3_era_hint"`: optional period/subject prompt context.
- `"conceptual_illustration"`: `{"prompt": "...", "era_or_style": "...", "stamp_label": "AGVS ILLUSTRATED RECONSTRUCTION"}`.
