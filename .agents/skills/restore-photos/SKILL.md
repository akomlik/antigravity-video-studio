---
name: restore-photos
description: Restores and colorizes archival B&W/color scans, outpaints 4:3/1:1/9:16 stills to 4K 16:9 hero frames, renders 2.5D Living Memory parallax clips, auditions Warm Vintage conceptual story illustrations, and manages the native Lightroom Classic AGVSRestore.lrplugin via agvs-restore (configured centrally in studio.conf -> models.image_restore).
---

# Archival Photo Restoration, 4K Outpainting & Warm Vintage Story Illustrations (`/restore-photos`)

## Purpose
Use this skill whenever Alexander wants to:
1. Restore physical scan blemishes (dust, scratches, Newton rings, creases, halftone dots) and/or apply period-authentic 35mm film colorization to archival B&W photos (`1975+` film era, `1980–1984` Institute classmates, reunion slideshows).
2. Outpaint `4:3`, `1:1`, or `9:16` stills into full-bleed `16:9` 4K (`3840x2160`) video hero frames without cropping or stretching faces.
3. Audition 2–3 **AGVS Warm Vintage Editorial Illustrations / Cutaway Infographics** for narrated off-camera story beats (`AGVS ILLUSTRATED RECONSTRUCTION`) without burning English-only paragraphs into pixels (preserving `0.2s` lossless `universal_4k_remux`).
4. Install, verify, or configure the native Adobe Lightroom Classic plugin (`AGVSRestore.lrplugin`) and macOS Keychain API authentication (`agvs-restore store-key`).

> **Model-Agnostic Configuration & Full Reference Guide:**
> - Full architecture, Lightroom Classic setup, Smart-Folder stack rules, and timeline spec guide: [`docs/ARCHIVAL_RESTORE_AND_LIGHTROOM_PLUGIN.md`](../../../docs/ARCHIVAL_RESTORE_AND_LIGHTROOM_PLUGIN.md).
> - Active AI image engine is configured centrally in [`studio.conf`](../../../studio.conf) under `"models": {"image_restore": "..."}` (or `$AGVS_IMAGE_MODEL_ID`).
> - Output derivatives use generic Photoshop-style sequential naming (`<OrigStem>-01.jpg`, `<OrigStem>-02.jpg`, or `<OrigStem>-49.jpg` if `-48` already exists; 2nd-generation restores trace back to the root scan), pad/unpad non-standard darkroom crops for `0.00%` face stretch, record `XMP-xmpMM:PreservedFileName` + `Original Source File` (`EXIF and IPTC (AGVS)` Metadata panel preset) + `ModifyDate` (`Date Time`) + dynamic `Software="AGVS Restore (<model_id>)"`, and automatically hide underlying `Position 2..N` stack originals from Published Smart Folders (`Label = "stack"` + `_AGVS_Stacked_Original`; retroactive sync via `File -> Plug-in Extras -> AGVS Sync Top-of-Stack for Smart Folders`).
> - **Soviet & Ukrainian Military Uniform Color Accuracy Law:**
>   1. **Soviet Navy (`ВМФ СССР`) Officer Uniforms (e.g. Alexander's father Peter Komlik's 25-year land/shore naval career in Sevastopol, `8805-21..30.jpg`):** Double-breasted 6-button naval officer tunics, trousers, and ties (`тужурка и брюки ВМФ`) are **PURE ACHROMATIC JET BLACK wool (`чёрная шерсть`, NEVER Western US/Royal Navy dark blue!)** with **warm metallic GOLD** shoulder boards (`золотые погоны`), **GOLD** collar anchor & oak-leaf embroidery, and **GOLD** naval buttons. Reference swatch: `03_Style_Presets/assets/uniform_refs/soviet_vmf_black_officer_tunic_ref.jpg` (`--reference-image`).
>   2. **Late-USSR / 1992 Ukrainian `ОВК` Ground Forces (`M69/M88`):** Single-breasted officer parade dress tunics (with white shirt & golden parade belt) are **sea-wave teal-green (`цвет морской волны`)**, while everyday officer service and enlisted (`рядовые`) uniforms are **olive-khaki (`защитный оливковый`)**.

## Core Commands (`agvs-restore`)

### 1. One-Time Lightroom Classic Plugin & macOS Keychain Setup
```bash
./.venv/bin/agvs-restore install-lr-plugin
./.venv/bin/agvs-restore store-key
./.venv/bin/agvs-restore doctor
```

### 2. Archival Photo Restoration, Colorization & 16:9 Outpainting
```bash
# Restore + period-authentic 35mm colorize (exact 1:1 source dimensions, smart 1K/2K/4K API tiering)
./.venv/bin/agvs-restore restore \
  --input "<photo_or_folder>" \
  --mode restore_and_colorize \
  --era-hint "1980s university classmates, natural 35mm film tones"

# Bulk folder restoration at 50% off via Gemini Batch API + 2K API billing cap
./.venv/bin/agvs-restore restore \
  --input "<folder>" \
  --mode restore_and_colorize \
  --resolution match_source_2k_cap \
  --thinking-level minimal \
  --batch-api

# Restore physical scratches/dust ONLY while preserving original monochrome B&W
./.venv/bin/agvs-restore restore --input "<photo>" --mode restore_only

# Outpaint 4:3 / 9:16 hero still to 16:9 4K (3840x2160)
./.venv/bin/agvs-restore restore --input "<photo>" --mode outpaint_16x9
```

### 3. Audition Warm Vintage Conceptual Story Illustrations
```bash
./.venv/bin/agvs-restore illustrate \
  --project-dir "<project_folder>" \
  --prompt "Forgotten cycling jacket left in an overhead airliner bin before landing in Palma, cutaway cabin diagram" \
  --candidates 2
```
Saves `3840x2160` candidates stamped with `AGVS ILLUSTRATED RECONSTRUCTION` into `<project_folder>/.proxies/ai_candidates/`.

### 4. Declarative `timeline_spec.json` Cut Fields
Inside any cut of `timeline_spec.json`:
- `"archival_treatment"`: `"none"` | `"memory_dissolve"` | `"restored_color"` | `"restored_bw"` | `"living_parallax"`
  - `"memory_dissolve"` automatically detects existing Lightroom/Photoshop `<stem>-NN.jpg`/`.tif` siblings with **zero** API calls, holds original B&W for `~30%` (`1.0s–1.3s`), cross-dissolves (`1.0s`) into restored color, and applies unified Ken Burns motion on V1.
- `"outpaint_16x9": true`: renders full-bleed `3840x2160` outpainted frame instead of 62% blurred-pillarbox PiP.
- `"era_hint"`: optional period/subject prompt context.
- `"conceptual_illustration"`: `{"prompt": "...", "era_or_style": "...", "stamp_label": "AGVS ILLUSTRATED RECONSTRUCTION"}`.
