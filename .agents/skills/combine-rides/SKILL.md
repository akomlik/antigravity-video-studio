---
name: combine-rides
description: Glues 2..N split Garmin .FIT, .TCX, and/or .GPX ride files into one continuous offline Full-ride-combined.fit and Full-ride-combined.gpx (like fitfiletools.com/combiner, without private GPS uploads or lap-timestamp bugs), auto-ordering files chronologically, skipping dummy ConnectIQ saves, and preserving 100% of laps and true 1Hz .FIT enhanced_speed.
---

# `/combine-rides` — Offline Split-Ride `.FIT` / `.TCX` / `.GPX` Combiner (`agvs-combine-rides`)

Use this skill whenever a cycling ride, run, or hike was split across two or more Garmin Edge / watch / phone recordings (accidental stop/save, head-unit reboot, battery swap, or mixed `.fit` + `.tcx` + `.gpx` sources) and needs to be glued into a single continuous telemetry master.

## Why `agvs-combine-rides` Beats `fitfiletools.com/combiner` & Strava

1. **100% Offline & Private:** Zero uploading of private GPS coordinates to third-party web tools.
2. **True Lap End Timestamps Fixed:** `fitfiletools.com/combiner` writes `lap.timestamp = session.start_time` (`<= lap.start_time`) and drops `session.enhanced_max_speed` to `None`. `agvs-combine-rides` writes every lap's true `timestamp = start_time + total_elapsed_time` and preserves `session.enhanced_max_speed`.
3. **Defeats Strava's 5-Second `velocity_smooth` Peak Shaving:** Preserves genuine 1Hz Garmin `.FIT` `enhanced_speed` (`|accel| <= 4.5 m/s^2`, e.g. `45.73 MPH` held for 2s before braking vs. Strava's 5s rolling-window `45.2 MPH`).
4. **Automatic Chronological Ordering & Dummy-Save Filtering:** Pass files in any order (or pass `--date YYYY-MM-DD` / `--dir <project_dir>`). Files are auto-sorted `1st, 2nd, ..., Nth` by true UTC start time, while `0`-trackpoint or `< 50m` ConnectIQ registration saves (such as Xert key-check dummy `.fit` files) are automatically skipped with a clear audit log.
5. **Dual `.FIT` + `.GPX` Output:** Emits both a CRC-verified binary Garmin **`.fit`** (ready for Strava / Garmin Connect / TrainingPeaks / `fitdecode`) and a rich 1Hz **`.gpx`** (`<power>`, `<speed>`, `<gpxtpx:TrackPointExtension>`, and `<gpxdata:lap>` summary blocks).

## CLI Usage

### 1. Auto-Discover & Combine Split Parts for a Ride Date (Scans Project Folder + `garmin_fit` Cache)
```bash
./.venv/bin/agvs-combine-rides \
  --date 2026-12-29 \
  --dir ~/Movies/2026/2026-12-28_Last_Ride_Z4_Intervals \
  --out-fit ~/Movies/2026/2026-12-28_Last_Ride_Z4_Intervals/Full-ride-combined.fit \
  --out-gpx ~/Movies/2026/2026-12-28_Last_Ride_Z4_Intervals/Palm_Springs.gpx
```

### 2. Combine Any Explicit Mix of `.fit`, `.tcx`, and `.gpx` Files (Order-Independent)
```bash
./.venv/bin/agvs-combine-rides \
  part_afternoon.fit part_morning.tcx part_detour.gpx \
  --title "Full Combined Ride" \
  --out-fit ./Full-ride-combined.fit \
  --out-gpx ./Full-ride-combined.gpx
```

### 3. Inspect JSON Audit Summary (Ordered Parts, Skipped Dummy Files, All Laps & Max Speed)
```bash
./.venv/bin/agvs-combine-rides --date 2026-12-29 --no-fit --no-gpx --json
```

## Post-Combine Studio Workflow
Once `Full-ride-combined.fit` and `.gpx` are written into `<raw_project_dir>`, re-run `/ingest-media` (or `ingest_project_media`) so `project_manifest.json`, `transcript.md`, `V4` Live Telemetry HUD, `ClimbPro` / `DescentPro` (`animated_climb_scroll`), and `Lap Summary Cards` (`lap_summary_card`) pick up the unified distance, all lap boundaries, and true 1Hz `.FIT` speed automatically.
