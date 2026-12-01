"""
Unit tests for `agvs_core.lrcat_taxonomy`, `/lr-organize` skill shim,
and `agvs_core.flashback_lrcat.stage_developed_photo_via_mcp`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agvs_core.config import get_studio_root
from agvs_core.flashback_lrcat import stage_developed_photo_via_mcp
from agvs_core.lrcat_taxonomy import (
    audit_catalog,
    audit_connection,
    build_readonly_sqlite_uri,
    connect_lrcat_readonly,
    render_taxonomy_markdown_report,
)


def _populate_mock_taxonomy_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE Adobe_images (
            id_local INTEGER PRIMARY KEY
        );
        CREATE TABLE AgLibraryKeyword (
            id_local INTEGER PRIMARY KEY,
            name TEXT,
            lc_name TEXT,
            parent INTEGER,
            keywordType TEXT,
            includeOnExport INTEGER DEFAULT 1
        );
        CREATE TABLE AgLibraryKeywordImage (
            id_local INTEGER PRIMARY KEY AUTOINCREMENT,
            image INTEGER,
            tag INTEGER
        );
        CREATE TABLE AgLibraryFace (
            id_local INTEGER PRIMARY KEY,
            image INTEGER,
            ignored INTEGER DEFAULT 0
        );
        CREATE TABLE AgLibraryKeywordFace (
            id_local INTEGER PRIMARY KEY AUTOINCREMENT,
            face INTEGER,
            tag INTEGER,
            userReject INTEGER DEFAULT 0
        );
        CREATE TABLE AgLibraryKeywordSynonym (
            id_local INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword INTEGER,
            name TEXT,
            lc_name TEXT
        );

        -- 6 photos in catalog
        INSERT INTO Adobe_images (id_local) VALUES (1), (2), (3), (4), (5), (6);

        -- Lightroom internal nameless root sentinel (id_local=20)
        INSERT INTO AgLibraryKeyword VALUES (20, NULL, NULL, NULL, NULL, 1);

        -- Hierarchy branches: People|Family|Nina Komlik, People|Friends|Institute|Alexey Ilyashov, Places|Spain|Mallorca
        INSERT INTO AgLibraryKeyword VALUES (100, 'People', 'people', 20, NULL, 0);
        INSERT INTO AgLibraryKeyword VALUES (101, 'Family', 'family', 100, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (102, 'Nina Komlik', 'nina komlik', 101, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (103, 'Friends', 'friends', 100, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (104, 'Institute', 'institute', 103, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (105, 'Alexey Ilyashov', 'alexey ilyashov', 104, NULL, 1);

        -- Duplicate root person Face keywords created by People View
        INSERT INTO AgLibraryKeyword VALUES (201, 'Nina Komlik', 'nina komlik', 20, 'person', 1);
        INSERT INTO AgLibraryKeyword VALUES (202, 'Alexey Ilyashov', 'alexey ilyashov', 20, 'person', 1);

        -- Un-nested root person Face tag (no nested duplicate, co-occurs with Institute on photo 5)
        INSERT INTO AgLibraryKeyword VALUES (203, 'Victor Komlik', 'victor komlik', 20, 'person', 1);

        -- Bilingual Cyrillic vs Latin near-duplicate
        INSERT INTO AgLibraryKeyword VALUES (301, 'Максим Фролов', 'максим фролов', 104, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (302, 'Maksim Frolov', 'maksim frolov', 20, 'person', 1);

        -- Flat vs nested topical duplicate + synonym
        INSERT INTO AgLibraryKeyword VALUES (400, 'Places', 'places', 20, NULL, 0);
        INSERT INTO AgLibraryKeyword VALUES (401, 'Spain', 'spain', 400, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (402, 'Mallorca', 'mallorca', 401, NULL, 1);
        INSERT INTO AgLibraryKeyword VALUES (403, 'Mallorca', 'mallorca', 20, NULL, 1);
        INSERT INTO AgLibraryKeywordSynonym (keyword, name, lc_name) VALUES (402, 'Majorca', 'majorca');

        -- True orphan zero-photo, zero-face tag
        INSERT INTO AgLibraryKeyword VALUES (500, 'StaleUnusedTag', 'staleunusedtag', 20, NULL, 1);

        -- KeywordImage assignments
        INSERT INTO AgLibraryKeywordImage (image, tag) VALUES
            (1, 102),
            (2, 201),
            (3, 105),
            (4, 202),
            (5, 104),
            (5, 301),
            (6, 302),
            (1, 402),
            (2, 403);

        -- Face regions linked to root person tags 201 (Nina) and 203 (Victor)
        INSERT INTO AgLibraryFace (id_local, image, ignored) VALUES
            (1001, 2, 0),
            (1002, 3, 0),
            (1003, 5, 0);
        INSERT INTO AgLibraryKeywordFace (face, tag, userReject) VALUES
            (1001, 201, 0),
            (1002, 201, 0),
            (1003, 203, 0);
        """
    )
    conn.commit()


def test_in_memory_taxonomy_detects_split_face_duplicates_bilingual_and_orphans() -> None:
    conn = sqlite3.connect(":memory:")
    _populate_mock_taxonomy_schema(conn)

    report = audit_connection(conn, catalog_name="mock_memory.lrcat")
    conn.close()

    summary = report["summary"]
    assert summary["total_catalog_photos"] == 6
    assert summary["split_face_hierarchy_count"] == 2
    assert summary["duplicate_group_count"] == 3  # Nina, Alexey, Mallorca
    assert summary["true_orphan_tag_count"] == 1

    # Verify split root person Face vs nested hierarchy detection
    by_name = {g["display_name"]: g for g in report["duplicate_groups"]}
    nina_group = by_name["Nina Komlik"]
    assert nina_group["category"] == "split_face_and_hierarchy"
    assert nina_group["canonical_path"] == "People|Family|Nina Komlik"
    assert nina_group["consolidation_mode"] == "hybrid_face_safe"
    assert nina_group["redundant_has_faces"] is True
    assert nina_group["photos_missing_canonical"] == 2  # photos 2 and 3 via face/keyword

    alexey_group = by_name["Alexey Ilyashov"]
    assert alexey_group["category"] == "split_face_and_hierarchy"
    assert alexey_group["canonical_path"] == "People|Friends|Institute|Alexey Ilyashov"
    assert alexey_group["consolidation_mode"] == "mcp_auto"  # 0 face boxes on root node 202
    assert alexey_group["redundant_has_faces"] is False

    mallorca_group = by_name["Mallorca"]
    assert mallorca_group["category"] == "flat_vs_nested_keyword"
    assert mallorca_group["canonical_path"] == "Places|Spain|Mallorca"
    assert mallorca_group["consolidation_mode"] == "mcp_auto"

    # Verify un-nested root person co-occurrence path proposal (Victor on photo 5 with Institute)
    unnested = {u["name"]: u for u in report["unnested_root_person_tags"]}
    assert "Victor Komlik" in unnested
    assert unnested["Victor Komlik"]["proposed_target_path"] == "People|Friends|Institute|Victor Komlik"
    assert unnested["Victor Komlik"]["action"] == "ui_drag_to_preserve_faces"

    # Verify bilingual Cyrillic <-> Latin transliteration detection
    bilingual_pairs = [
        (c["primary_path"], c["secondary_path"])
        for c in report["near_duplicate_candidates"]
        if c["match_type"] == "bilingual_transliteration"
    ]
    assert ("People|Friends|Institute|Максим Фролов", "Maksim Frolov") in bilingual_pairs

    # Verify true orphan vs structural hierarchy container distinction
    true_orphans = [o["full_path"] for o in report["orphan_zero_photo_tags"] if o["is_true_orphan"]]
    containers = [o["full_path"] for o in report["orphan_zero_photo_tags"] if o["is_hierarchy_container"]]
    assert true_orphans == ["StaleUnusedTag"]
    assert "People" in containers
    assert "Places" in containers

    md = render_taxonomy_markdown_report(report)
    assert "People|Family|Nina Komlik" in md
    assert "StaleUnusedTag" in md


def test_readonly_mode_ro_enforcement_and_zero_absolute_paths(tmp_path: Path) -> None:
    lrcat_file = tmp_path / "My Catalog Space.lrcat"
    setup_conn = sqlite3.connect(str(lrcat_file))
    _populate_mock_taxonomy_schema(setup_conn)
    setup_conn.close()

    uri = build_readonly_sqlite_uri(lrcat_file)
    assert "?mode=ro" in uri
    assert "My%20Catalog%20Space.lrcat" in uri

    with pytest.raises(ValueError):
        build_readonly_sqlite_uri(":memory:")

    ro_conn = connect_lrcat_readonly(lrcat_file)
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("DELETE FROM AgLibraryKeyword WHERE id_local = 500")
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("INSERT INTO AgLibraryKeyword (id_local, name) VALUES (999, 'IllegalWrite')")
    finally:
        ro_conn.close()

    out_md = tmp_path / "audit.md"
    report = audit_catalog(lrcat_path=lrcat_file, out_md=out_md)
    assert report["catalog_name"] == "My Catalog Space.lrcat"
    md_text = out_md.read_text(encoding="utf-8")
    assert "/" + "Users/" not in md_text
    assert "/" + "Volumes/" not in md_text


def test_lr_organize_skill_and_thin_shim_limit() -> None:
    root = get_studio_root()
    skill_md = root / ".agents/skills/lr-organize/SKILL.md"
    shim_py = root / ".agents/skills/lr-organize/scripts/audit_lr_keywords.py"

    assert skill_md.exists()
    assert shim_py.exists()

    shim_text = shim_py.read_text(encoding="utf-8")
    shim_lines = shim_text.splitlines()
    assert len(shim_lines) <= 40, f"Shim exceeds 40 lines: {len(shim_lines)}"
    assert "agvs_core.lrcat_taxonomy" in shim_text
    assert "/" + "Users/" not in shim_text
    assert "/" + "Volumes/" not in shim_text


def test_hybrid_stage_developed_photo_via_mcp(tmp_path: Path) -> None:
    lrcat_file = tmp_path / "Hybrid.lrcat"
    pulls_dir = tmp_path / "Archival_Pulls"
    pub_4k_dir = pulls_dir / "LR_Published_4K"
    pub_4k_dir.mkdir(parents=True)
    published_jpg = pub_4k_dir / "P1010001.jpg"
    published_jpg.write_bytes(b"FAKE_4K_JPEG")

    conn = sqlite3.connect(str(lrcat_file))
    conn.executescript(
        f"""
        CREATE TABLE AgLibraryRootFolder (id_local INTEGER PRIMARY KEY, absolutePath TEXT, name TEXT);
        CREATE TABLE AgLibraryFolder (id_local INTEGER PRIMARY KEY, rootFolder INTEGER, pathFromRoot TEXT);
        CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, folder INTEGER, baseName TEXT, extension TEXT);
        CREATE TABLE Adobe_images (id_local INTEGER PRIMARY KEY, rootFile INTEGER);
        CREATE TABLE Adobe_imageDevelopSettings (
            id_local INTEGER PRIMARY KEY,
            image INTEGER,
            hasDevelopAdjustments INTEGER,
            hasDevelopAdjustmentsEx REAL
        );

        INSERT INTO AgLibraryRootFolder VALUES (1, '{tmp_path.as_posix()}/Originals/', 'Originals');
        INSERT INTO AgLibraryFolder VALUES (10, 1, '2023/Mallorca/');
        -- Photo 1001: already published JPEG
        INSERT INTO AgLibraryFile VALUES (100, 10, 'P1010001', 'PEF');
        INSERT INTO Adobe_images VALUES (1001, 100);
        INSERT INTO Adobe_imageDevelopSettings VALUES (1, 1001, NULL, 1.0);

        -- Photo 1002: un-exported Pentax .PEF RAW needing MCP Develop export
        INSERT INTO AgLibraryFile VALUES (101, 10, 'IMGP2023', 'PEF');
        INSERT INTO Adobe_images VALUES (1002, 101);
        INSERT INTO Adobe_imageDevelopSettings VALUES (2, 1002, NULL, 1.0);

        -- Photo 1003: edited .HEIC (hasDevelopAdjustments == 1) needing MCP Develop export
        INSERT INTO AgLibraryFile VALUES (102, 10, 'IMG_9001', 'HEIC');
        INSERT INTO Adobe_images VALUES (1003, 102);
        INSERT INTO Adobe_imageDevelopSettings VALUES (3, 1003, 1, NULL);
        """
    )
    conn.close()

    archival_dest = tmp_path / "project" / "archival"
    mcp_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_mcp_caller(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        mcp_calls.append((tool, args))
        if tool == "export_photos":
            pid = args["photo_ids"][0]
            stem = "IMGP2023" if pid == 1002 else "IMG_9001"
            out_file = Path(args["destination"]) / f"{stem}.jpg"
            out_file.write_bytes(b"RENDERED_DEVELOP_4K")
            return {"success": True, "exported": 1, "destination": args["destination"]}
        raise AssertionError(f"Unexpected tool: {tool}")

    # 1. Published photo 1001 reuses LR_Published_4K via relative symlink without calling MCP
    res_pub = stage_developed_photo_via_mcp(
        1001, archival_dest, lrcat_path=lrcat_file, archival_pulls_dir=pulls_dir, mcp_caller=fake_mcp_caller
    )
    assert res_pub["status"] == "reused_published"
    assert res_pub["needs_mcp_export"] is False
    assert len(mcp_calls) == 0
    assert Path(res_pub["output_path"]).is_symlink()
    assert not Path(res_pub["output_path"]).readlink().is_absolute()

    # 2. Un-exported .PEF RAW 1002 renders 4K JPEG via MCP export_photos
    res_raw = stage_developed_photo_via_mcp(
        1002, archival_dest, lrcat_path=lrcat_file, archival_pulls_dir=pulls_dir, mcp_caller=fake_mcp_caller
    )
    assert res_raw["status"] == "exported_via_mcp"
    assert res_raw["needs_mcp_export"] is True
    assert Path(res_raw["output_path"]).read_bytes() == b"RENDERED_DEVELOP_4K"
    assert mcp_calls[-1][0] == "export_photos"
    assert mcp_calls[-1][1]["width"] == 3840

    # 3. Edited .HEIC 1003 falls back to staging AGVS_Export_Queue collection if export_photos errors
    queue_calls: list[str] = []

    def fallback_mcp_caller(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        queue_calls.append(tool)
        if tool == "export_photos":
            raise RuntimeError("export busy")
        return {"success": True}

    res_queue = stage_developed_photo_via_mcp(
        1003, archival_dest, lrcat_path=lrcat_file, archival_pulls_dir=pulls_dir, mcp_caller=fallback_mcp_caller
    )
    assert res_queue["status"] == "staged_in_collection"
    assert res_queue["collection"] == "AGVS_Export_Queue"
    assert queue_calls == ["export_photos", "create_collection", "add_to_collection"]
