---
name: roadtrip
description: Offline & low-connectivity road-trip toolkit for AGVS. Checks unpublished backlog readiness, transcribes spoken EN/RU/UA camera dialogue 100% offline via Apple Silicon Metal whisper.cpp, drafts Storyboard outlines or indexes contact-strip subclips offline via local Ollama (gemma3:12b), pre-caches Esri GPX topo tiles, and cleans up verified YouTube+Flickr exports.
---

# Road-Trip & Offline Studio Workflow (`/roadtrip`)

## Purpose
Allows Alexander to keep cutting, reviewing, and rendering 4K AGVS backlog films in a moving car or low-signal area (e.g. passenger seat in the Tesla over USB-tethered iPhone Low Data Mode or 0-bar highway stretches).

## Commands (`agvs_core.roadtrip_offline` & `agvs_core.export_cleanup`)

### 1. Check Offline Readiness & Unpublished Backlog
```bash
./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py status --year 2026
```

### 2. Offline Speech-to-Text Dialogue Transcription (0 Internet Required)
Transcribes all `.MOV`/`.MP4` camera clips in `<folder>` using Apple M5 Metal GPU `whisper-cli` (`~/.cache/whisper/ggml-large-v3-turbo.bin`) and writes `.proxies/offline_transcripts.json` + `project_manifest.json` dialogue tags:
```bash
./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py transcribe "~/Movies/2026/<folder>"
```

### 3. Offline Storyboard Draft via Local Ollama (`gemma3:12b`, 0 Internet Required)
Synthesizes candidate Controlling Ideas (`Сверхзадача`), localized `EN` (Imperial) / `UA` & `RU` (Metric) titles, and a dialogue-aware scene map completely offline:
```bash
./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py draft-storyboard "~/Movies/2026/<folder>" --notes "Optional 1-2 line story note"
```

### 4. Offline Media Ingest (`AGVS_OFFLINE=1`)
When ingesting a newly air-dropped folder in a 0-bar dead zone, prefix with `AGVS_OFFLINE=1` so contact-strip subclip indexing routes directly to local `ollama` (`gemma3:12b`) with zero network waits:
```bash
AGVS_OFFLINE=1 ./.venv/bin/python ./.agents/skills/ingest-media/scripts/ingest_and_sync_media.py --project-dir "~/Movies/2026/<folder>" --genre auto
```

### 5. Pre-Cache Esri GPX Topo Tiles (Before Leaving Wi-Fi)
```bash
./.venv/bin/python ./.agents/skills/roadtrip/scripts/roadtrip.py precache-tiles --year 2026
```

### 6. Clean Up Confirmed YT+Flickr Exported MP4s
```bash
./.venv/bin/python -m agvs_core.export_cleanup --year 2026
```
