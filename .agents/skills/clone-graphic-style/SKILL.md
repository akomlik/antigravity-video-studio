---
name: clone-graphic-style
description: Reverse-engineers broadcast graphic design tokens (card RGBA colors, border/accent palette, corner radius, elevation-fill colors, and animation feel) from any screenshot, local video frame, or YouTube URL + timestamp via Gemini Vision, saving reusable JSON presets under 03_Style_Presets/<name>.json for AGVS V2 animated overlays (animated_climb_profile, animated_stat_gauge, animated_lower_third).
---

# Broadcast Graphic Style Extractor (`/clone-graphic-style`)

## Purpose
Instead of writing long prose prompts describing card colors, fonts, borders, and layout proportions, drop **any screenshot, local video clip, or YouTube URL (`--timestamp MM:SS`)** whose graphic style you like (e.g., *Tour de France* climb profiles, *GCN* telemetry gauges, *EF Gone Racing* editorial lower-thirds) and reverse-engineer its exact design tokens into `03_Style_Presets/<name>.json`.

## Quick Usage

### 1. List Built-In & Custom Presets
```bash
./.venv/bin/python ./.agents/skills/clone-graphic-style/scripts/clone_graphic_style.py --list
```
Built-in presets ready out of the box:
- `vintage_parchment` (Default AGVS Warm Mediterranean Parchment & Postage Ink)
- `tdf_broadcast_dark` (Dark Glassmorphic Yellow Pro-Cycling Broadcast)
- `gcn_clean_crimson` (High-Contrast Clean White & Crimson Peloton Telemetry)

### 2. Clone Style From Screenshot or YouTube Timestamp
```bash
# From a screenshot in chat or disk:
./.venv/bin/python ./.agents/skills/clone-graphic-style/scripts/clone_graphic_style.py \
  --source "/path/to/reference_screenshot.png" \
  --name "ef_editorial" \
  --notes "Keep crisp dark card background and neon pink accent bar"

# Directly from a YouTube URL + timestamp:
./.venv/bin/python ./.agents/skills/clone-graphic-style/scripts/clone_graphic_style.py \
  --source "https://www.youtube.com/watch?v=EXAMPLE" \
  --timestamp "02:14" \
  --name "custom_climb_card"
```

### 3. Use in `timeline_spec.json` (`overlays[]`)
Reference `"style_preset": "<name>"` on any animated `V2` motion-graphic overlay (`agvs_core.motion_graphics` renders straight-alpha 30fps ProRes 4444 `.mov` files automatically for both `EN` Imperial and `RU` Metric editions):

```json
{
  "kind": "animated_climb_profile",
  "file": "climb_panorama_hill.mov",
  "start_s": 58.2,
  "dur_s": 4.8,
  "style_preset": "vintage_parchment",
  "gpx_file": "ride.gpx",
  "start_idx": 92,
  "end_idx": 422,
  "title": "W PANORAMA HILL · PALM SPRINGS",
  "title_ru": "ПОДЪЁМ W PANORAMA HILL",
  "position": "bottom_left"
},
{
  "kind": "animated_stat_gauge",
  "file": "gauge_sprint_pr.mov",
  "start_s": 120.0,
  "dur_s": 4.6,
  "style_preset": "tdf_broadcast_dark",
  "title": "STRAVA SEGMENT · MCCLELLAN DIP",
  "title_ru": "СЕГМЕНТ STRAVA · МАККЛЕЛЛАН-ДИП",
  "pill": "22s FASTER",
  "pill_ru": "-22 СЕК",
  "value": 431,
  "unit": "W AVG",
  "unit_ru": "ВТ СР.",
  "subtitle": "0:33 vs 0:55 Pre-Trip",
  "subtitle_ru": "0:33 против 0:55 до поездки",
  "bar_ratio": 0.88,
  "compare_ratio": 0.48,
  "compare_label": "Pre-Mallorca Baseline: 208 W (0:55)",
  "compare_label_ru": "До Майорки: 208 Вт (0:55)",
  "position": "bottom_left"
},
{
  "kind": "animated_lower_third",
  "file": "lt_landmark.mov",
  "start_s": 145.0,
  "dur_s": 4.5,
  "style_preset": "vintage_parchment",
  "title": "THE WILLOWS HISTORIC INN · 1924",
  "subtitle": "Mediterranean Foothill Villa · Palm Springs, CA",
  "title_ru": "THE WILLOWS HISTORIC INN · 1924",
  "subtitle_ru": "Историческая вилла у подножия Сан-Хасинто",
  "position": "bottom_left"
}
```
