---
name: lr-organize
description: >-
  Audits and organizes Adobe Lightroom Classic keywords, duplicate Face-recognition
  (person) tags, hierarchy branches, and bilingual synonyms using a safe Hybrid
  SQLite-Read + Live MCP-Write workflow. Use when the user invokes /lr-organize or
  asks to audit, deduplicate, nest, rename, or clean up Lightroom Classic keywords
  and face labels in the Antigravity Desktop App or agy CLI.
---

# Lightroom Classic Keyword & Face-Tag Organizer (`/lr-organize`)

## Architecture & Safety Invariant
This workflow uses a **Hybrid SQLite-Read + Live MCP-Write** architecture:
- **Read-Only SQLite Discovery (`<100ms`):** Inspects `.lrcat` tables (`AgLibraryKeyword`, `AgLibraryKeywordImage`, `AgLibraryFace`, `AgLibraryKeywordFace`, `AgLibraryKeywordSynonym`) in strict read-only URI mode (`?mode=ro` + `PRAGMA query_only = ON`) whether Lightroom Classic is open or closed.
- **Zero Direct SQL Writes:** **Never** execute `INSERT`, `UPDATE`, or `DELETE` SQL queries against a `.lrcat` file. Lightroom Classic caches its keyword tree and face boxes in RAM and writes XMP asynchronously. All catalog mutations happen exclusively via the `lightroom` MCP server (`@mskalski/lightroom-mcp`) through Lightroom Classic's official Lua SDK.

---

## Stage 1 — Fast SQLite Audit (`<1s`, Lightroom Open or Closed)

1. Run the read-only taxonomy auditor shim [audit_lr_keywords.py](./scripts/audit_lr_keywords.py):
   ```bash
   python3 ./.agents/skills/lr-organize/scripts/audit_lr_keywords.py --out-json 00_Archive_Indexes/lr_keyword_audit_report.json
   ```
   This invokes `agvs_core.lrcat_taxonomy.audit_catalog()` and generates `00_Archive_Indexes/lr_keyword_audit_report.md` (plus `.json` for exact `id_local` / photo lookups).
2. Read `00_Archive_Indexes/lr_keyword_audit_report.md` and present a concise summary table to the user covering:
   - **Top Duplicate / Split Face + Keyword Pairs:** Showing photo counts (`KeywordImage`), face-box counts (`KeywordFace`), missing-canonical photo counts, and consolidation mode (`mcp_auto` vs. `hybrid_face_safe`).
   - **Un-nested Root-Level Person / Face Tags:** Flat `keywordType = 'person'` tags at root level with their co-occurrence-inferred target hierarchy path (e.g., `Family|<Name>`, `People|Friends|Institute|<Name>`, `School_39|<Name>`, `Cycling|SJBC|clubmates|<Name>`, `Places|Europe|Spain|Mallorca|<Name>`).
   - **Near-Duplicate & Bilingual / Transliteration Candidates:** Cyrillic/Latin pairs, spelling variants, punctuation variants, and singular/plural splits.
   - **True Orphan Tags (`0` photos, `0` faces, `0` tagged descendants):** Explicitly distinguished from structural parent containers (`0` direct photos but `>0` subtree photos, which must be preserved).

---

## Stage 2 — Interactive Human-in-the-Loop Approval Gate

1. **Mandatory Approval:** Never modify keywords in Lightroom Classic without explicit user approval of the proposed mapping table (use `ask_question` or present a numbered batch plan for confirmation).
2. **Clearly Separate MCP-Automated Actions vs. Lightroom UI Actions:**
   - **One-Time Lightroom Classic Prevention Tip:** Recommend right-clicking the top-level `People` (or `friends` / `Family`) container keyword in Lightroom Classic's **Keyword List** panel and enabling **"Put New Person Keywords Inside This Keyword"** so future People View face tags land inside the hierarchy automatically.
   - **Pure Keyword Duplicates (`mcp_auto`, `face_count == 0` on redundant node):** 100% automatable via MCP (`set_keywords` to assign the canonical `Parent|Child|Leaf` path, then detach the redundant flat keyword).
   - **Face-Linked `person` Nodes (`hybrid_face_safe` / `ui_drag_to_preserve_faces`, `face_count > 0`):**
     - Deleting a `person` keyword in Lightroom Classic deletes its `AgLibraryKeywordFace` bounding-box links.
     - **If no nested duplicate exists yet:** A quick UI drag-and-drop of the root `person` tag onto its target parent folder in Lightroom Classic's **Keyword List** panel moves it into the hierarchy while preserving 100% of `AgLibraryFace` bounding boxes.
     - **If a nested duplicate already exists:** MCP `set_keywords` can safely add the canonical hierarchical path (`Family|<Name>`, `friends|<Name>`, etc.) to every photo carrying the flat Face tag without deleting the Face-linked node unless the user explicitly asks to remove it.
   - **Pre-People Legacy Plain Keyword (`keywordType = None`) vs. `Person` (`keywordType = 'person'`) Split & Stack Sync (`docs/LIGHTROOM_CHEAT_SHEET.md`):**
     - Archival scans imported before Lightroom People View often carry a plain keyword (`keywordType = None`) while newer face-tagged photos create a second `person`-type node with the same name (e.g. `165` plain `Nina Komlik` + `10` `person` `Nina Komlik`). When consolidating, always preserve the `person`-type node (keeping `AgLibraryKeywordFace` boxes intact); when only a plain keyword exists for a person, advise right-clicking it in **Keyword List -> "Convert Keyword Tags to Person Keywords"** (and scoping People View **`O`** to one folder/Smart Collection like `Institute-40` at a time).
     - Also check `AgLibraryStackImage` pairs (`_AGVS_Stacked_Original` <-> `_AGVS_Restored`): propagate person keywords present on either stack member across all members of that stack via MCP `set_keywords(..., create_missing=False)` so restored `-NN.jpg` stack tops inherit 100% of person tags.

---

## Stage 3 — Automated MCP Batch Consolidation

Once the user approves a batch of mappings:

1. **Verify Live `lightroom` MCP Connection:**
   - Call `list_keywords` (e.g. `{"limit": 10}`) or `get_photo_stats` on the `lightroom` MCP server.
   - If the bridge reports disconnected, ask the user to ensure **Lightroom Classic** is open and check **File -> Plug-in Manager -> Lightroom MCP -> Start Server** (plugin installed at `~/Library/Application Support/Adobe/Lightroom/Modules/LightroomMCP.lrplugin`).
2. **Resolve Photo IDs for Each Approved Mapping:**
   - Query the affected `Adobe_images.id_local` list in read-only mode (`?mode=ro`) from `AgLibraryKeywordImage` / `AgLibraryFace` (or via MCP `search_photos`), since `@mskalski/lightroom-mcp` resolves numeric `id_local` directly via `catalog:getPhotoByLocalId()`.
3. **Assign Canonical Hierarchical Paths:**
   - Batch-call `set_keywords` (up to 500–1000 `photo_ids` per batch):
     ```json
     {
       "photo_ids": [101, 102, 103],
       "add_keywords": ["Family|Nina Komlik"],
       "create_missing": true
     }
     ```
4. **Verify Hierarchy Assignment Before Detaching Redundant Flat Tags:**
   - Spot-check via `get_photo_metadata` (or batch `export_photo_metadata`) that the updated photos now carry the full `keywordPaths` entry (`"Family|Nina Komlik"`).
   - For `mcp_auto` (`face_count == 0`) redundant flat tags, detach the flat keyword via `set_keywords` (`remove_keywords: ["FlatTag"]`) or `remove_keyword_subtree` (`{"parent": "FlatBranch", "catalog_wide": true}`).
   - Use `rename_keyword` (`{"keyword": "OldPathOrName", "new_name": "NewName"}`) for in-place spelling/case fixes where no target collision exists.
5. **Immediate Rollback Support:**
   - If any batch operation needs immediate reversal, call `undo_last_step` with `{"confirm": true}` and re-run Stage 1 (`audit_lr_keywords.py`) to confirm catalog state.

---

## Companion Workflow: Automated Keeper Still Import, Review & Direct-From-Collection Delete (`agvs-hygiene import-stills`)

1. **Staging Collection (`Collections ▸ AGVS ▸ Last Import — To Review`):**
   - Because Adobe's Lua Plugin SDK (`LrCatalog:addPhoto`) bypasses Lightroom's interactive Import dialog, automated `agvs-hygiene import-stills --open-lr` runs never touch `Catalog ▸ Previous Import`.
   - Instead, each new import batch auto-clears and populates **`Collections ▸ AGVS ▸ Last Import — To Review`** (`1:1` parity with `Previous Import`), leaving all imported photos **unflagged (`U`)** with `0` Develop presets applied, stamping interpolated GPX coordinates, marking movie-used stills with a **`Green` Color Label (`label: "green"`)**, and attributing every movie-used still (both current-trip `.HEIC`s and historical flashbacks) under **`AGVS ▸ Movies ▸ <movie-name>`**.
2. **Deleting Junk Directly From the Collection (`Cmd + Opt + Shift + Delete` / `⌘⌥⇧⌫`):**
   - Inside any Lightroom Classic Collection, plain `Delete` only removes the photo from the collection.
   - Pressing **`Cmd + Opt + Shift + Delete` (`⌘⌥⇧⌫`)** ("Splat-Delete") immediately deletes the selected photo(s) from **both the Lightroom Catalog and disk (macOS Trash)** right inside `AGVS ▸ Last Import — To Review` without navigating to the folder (executes silently with no confirmation dialog).
3. **Never-Reimport Tombstone Ledger (`00_Archive_Indexes/lightroom_imported_stills_ledger.json`):**
   - Deleting a photo in Lightroom also removes its `AgParsedImportHash` row from `.lrcat`. AGVS prevents resurrecting culled stills (even movie-used ones deleted from Lightroom) by permanently recording every offered still in `00_Archive_Indexes/lightroom_imported_stills_ledger.json` (override only via `--force-reimport`).
