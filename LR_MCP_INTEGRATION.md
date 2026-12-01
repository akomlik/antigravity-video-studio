# Lightroom Classic MCP Integration, Taxonomy Auditor & AGVS v3.0 Hybrid Bridge

We are integrating **Lightroom Classic MCP** (`@mskalski/lightroom-mcp` / `Automaat/lightroom-mcp`) into both the **Antigravity Desktop App** and **`agy` CLI**, and building a **Hybrid SQLite-Read + MCP-Write** workflow that serves two goals:
1. **Standalone Lightroom Keyword & Face-Tag Organization:** Audit and clean up duplicate keywords, flat Face-recognition (`person`) tags that don't fold into my keyword hierarchy, and bilingual synonyms across my 35,000-photo catalog.
2. **AGVS v3.0 Hybrid Archival Bridge:** Keep `agvs_core/flashback_lrcat.py` for instant `<100m` SQLite discovery, and add an on-demand MCP bridge to export developed full-resolution JPEGs from `.PEF` / `.DNG` RAWs when a flashback photo isn't already exported to a published folder on disk.

Please implement this in 4 steps:

---

### 1. Install & Register `lightroom-mcp` for BOTH `agy` CLI and Antigravity Desktop App
1. **Install the Lightroom Classic Lua Plugin (`LightroomMCP.lrplugin`):**
   - Run `npx -y @mskalski/lightroom-mcp install-plugin` (or download/extract `LightroomMCP.lrplugin` from `https://github.com/Automaat/lightroom-mcp/releases/latest`) into:
     `~/Library/Application Support/Adobe/Lightroom/Modules/LightroomMCP.lrplugin`
   - Verify the plugin bundle exists on disk and lacks macOS Gatekeeper quarantine attributes (`xattr -dr com.apple.quarantine ~/Library/Application\ Support/Adobe/Lightroom/Modules/LightroomMCP.lrplugin`).
2. **Dual MCP Config Registration (Global + Workspace):**
   - Because `agy` CLI and the Antigravity Desktop App load global MCP servers from `~/.gemini/config/mcp_config.json` (allowing pure Lightroom workflows in *any* chat or directory) and workspace servers from `.agents/mcp_config.json`, safely merge the `"lightroom"` server entry into **both** files without overwriting any existing `mcpServers`:
     - `~/.gemini/config/mcp_config.json`
     - `.agents/mcp_config.json` (and `~/.gemini/antigravity-cli/mcp_config.json` if present on disk)
   - Use this exact server configuration (enabling all toolsets including `develop` and `masks`, with a 300s timeout for batch catalog operations):
     ```json
     {
       "mcpServers": {
         "lightroom": {
           "command": "npx",
           "args": ["-y", "@mskalski/lightroom-mcp"],
           "env": {
             "LIGHTROOM_MCP_TOOLSETS": "all"
           },
           "timeoutSeconds": 300,
           "disabled": false
         }
       }
     }
     ```

---

### 2. Build Read-Only SQLite Keyword & Face Auditor (`agvs_core/lrcat_taxonomy.py`)
**CRITICAL SAFETY INVARIANT:** Never mutate `.lrcat` SQLite tables directly from Python! All `.lrcat` SQLite connections MUST use read-only URI mode (`sqlite3.connect(f"file:{lrcat_path}?mode=ro", uri=True)`). All catalog mutations must happen exclusively through the live `lightroom` MCP server tools while Lightroom Classic is running.

Create `agvs_core/lrcat_taxonomy.py` to inspect `AgLibraryKeyword`, `AgLibraryKeywordImage`, `AgLibraryFace`, `AgLibraryKeywordFace`, and `AgLibraryKeywordSynonym` in my Lightroom `.lrcat` database and generate a structured Markdown/JSON **Taxonomy Health Report** covering:
1. **Full Hierarchy Tree Map:**
   - Reconstruct the complete parent-child keyword tree (`parent` -> `id_local`) with exact photo counts (`AgLibraryKeywordImage`), face-region counts (`AgLibraryKeywordFace`), `keywordType` (`"person"` vs regular), `includeOnExport` flags, and synonyms.
2. **Duplicate & Split Face-Name Detector:**
   - Identify every case where the same or case-insensitive name exists in multiple places (e.g., a root-level `keywordType = 'person'` Face tag created by People View AND a nested keyword inside a `People` / `Friends` / `Family` branch).
   - Identify un-nested `keywordType = 'person'` Face tags sitting at the root level (`parent IS NULL` or top-level) that haven't been folded into a parent category.
3. **Near-Duplicate & Bilingual / Transliteration Candidates:**
   - Flag visually or phonetically related tags (e.g., English vs. Russian/Ukrainian names, singular/plural, or hyphenated variants) that are candidates for merging or converting into `AgLibraryKeywordSynonym` entries.
4. **Orphan & Zero-Photo Tags:**
   - List keywords with `0` associated photos and `0` face regions.

---

### 3. Create Standalone Skill `/lr-organize` (`.agents/skills/lr-organize/SKILL.md`)
Create a new skill `/lr-organize` (usable both in the Antigravity Desktop App and `agy` CLI) with a thin CLI shim `.agents/skills/lr-organize/scripts/audit_lr_keywords.py` (<= 40 lines) that drives this exact human-in-the-loop workflow:
1. **Stage 1 — Fast SQLite Audit (<1s, Lightroom Can Be Open or Closed):**
   - Runs `agvs_core.lrcat_taxonomy.audit_catalog()` and writes `00_Archive_Indexes/lr_keyword_audit_report.md`.
   - Presents a concise summary table of:
     - Top duplicate / split Face + Keyword pairs (showing photo counts & face counts on each node).
     - Un-nested root-level Person/Face tags that need folding into the hierarchy.
     - Proposed target hierarchy path (e.g., `People|Family|...`, `People|Friends|Institute|...`, `Places|Europe|Spain|Mallorca|...`).
2. **Stage 2 — Interactive Approval Gate:**
   - Never modify keywords in Lightroom without explicit user approval of the proposed mapping table.
   - Note where Lightroom Classic requires a quick UI drag-and-drop (specifically: moving an existing Face-linked `person` node under a new parent in the Keyword List panel to preserve `AgLibraryFace` bounding-box links, or right-clicking the `People` root folder to set *"Put New Person Keywords Inside This Keyword"*) versus what the agent will execute automatically via MCP.
3. **Stage 3 — Automated MCP Batch Consolidation:**
   - Once approved, verify the `lightroom` MCP bridge is connected (`list_keywords` / `get_photo_stats`).
   - For photo keyword consolidations, batch-assign the canonical hierarchical path via MCP `set_keywords` (e.g., `People|Friends|...`), verify via `get_photo_metadata` that all photos now carry the parent-child hierarchy path, and detach the redundant flat keyword via `remove_keyword_subtree` or `set_keywords` removal.
   - Support `undo_last_step` if any batch step needs immediate rollback.

---

### 4. Wire Hybrid On-Demand RAW Export into `agvs_core/flashback_lrcat.py`
Enhance `agvs_core/flashback_lrcat.py` so AGVS v3.0 uses the hybrid pattern for movie projects (such as the October 2023 Mallorca Institute Reunion):
1. **Discovery Stays 100% SQLite (`flashback_lrcat.py`):**
   - Keep all GPS corridor (`<100m`), date-range, collection, person-keyword, and star-rating queries running directly against the `.lrcat` SQLite database in read-only mode.
2. **Resolution & Developed RAW Check:**
   - When a flashback candidate is selected for `Storyboard.md`:
     - First check if a high-resolution published JPEG already exists in the Lightroom Published HD folders on disk.
     - If the catalog entry only points to an un-exported RAW file (`.PEF`, `.DNG`, `.CR2`, `.NEF`) or a `.HEIC` that has non-destructive Lightroom Develop adjustments (`hasDevelopAdjustments == 1` in `.lrcat`), expose a helper `stage_developed_photo_via_mcp(photo_id, dest_dir)` that instructs the running Lightroom Classic instance (or stages a temporary `AGVS_Export_Queue` collection via MCP) to render a 4K JPEG with all Develop sliders, masks, and crops applied directly into the project's `archival/` folder.
3. **Unit Tests (`tests/test_lrcat_taxonomy.py`):**
   - Add fast unit tests using an in-memory SQLite mock of `AgLibraryKeyword`, `AgLibraryKeywordImage`, and `AgLibraryKeywordFace` verifying:
     - Detection of duplicate root `person` Face keywords vs. nested hierarchical keywords.
     - Read-only `?mode=ro` connection enforcement.
     - `<= 40` line limit on the new skill script shim.
   - Ensure the full `pytest` suite still runs in `< 1.5s` with `0` failures.
