from __future__ import annotations

import json
import plistlib
from pathlib import Path

from agvs_core.title_sync import (
    compact_sidebar_chat_title,
    match_conversations_to_projects,
    sync_project_finder_webloc_and_spotlight,
)


def test_compact_sidebar_chat_title_keeps_sidebar_tight_and_anchored() -> None:
    assert (
        compact_sidebar_chat_title("2026-12-17", "70s Smokie, AI Coach Roasts & CV Link Mysteries", max_subject_chars=36)
        == "2026-12-17 70s Smokie, AI Coach Roasts"
    )
    assert (
        compact_sidebar_chat_title("2026-12-14", "Chasing Two Desert Ravens at 28 MPH | Palm Springs", max_subject_chars=32)
        == "2026-12-14 Chasing Two Desert Ravens"
    )
    assert (
        compact_sidebar_chat_title("2026-11-25", '"PROVE WE NEVER FLEW TO CONGO?!"')
        == "2026-11-25 Prove We Never Flew to Congo?!"
        or compact_sidebar_chat_title("2026-11-25", '"PROVE WE NEVER FLEW TO CONGO?!"')
        == "2026-11-25 Prove We Never Flew To Congo?!"
    )
    # Already short title stays intact
    assert (
        compact_sidebar_chat_title("2026-12-10", "Indian Canyon Director's Cut")
        == "2026-12-10 Indian Canyon Director's Cut"
    )


def test_webloc_replaces_stale_bookmark_when_youtube_title_changes(tmp_path: Path) -> None:
    cat_dir = tmp_path / "04_Project_Catalog/2026/2026-12-17_CV_Link_Opener"
    raw_dir = tmp_path / "Movies/2026/2026-12-17_CV_Link_Opener"
    cat_dir.mkdir(parents=True)
    raw_dir.mkdir(parents=True)

    first = sync_project_finder_webloc_and_spotlight(
        "2026-12-17_CV_Link_Opener",
        "Old Initial Hook Title",
        "https://www.youtube.com/watch?v=W6NAJOboyWA",
        catalog_dir=cat_dir,
        raw_dir=raw_dir,
    )
    assert len(first) == 2
    assert (raw_dir / "YT — Old Initial Hook Title.webloc").exists()

    second = sync_project_finder_webloc_and_spotlight(
        "2026-12-17_CV_Link_Opener",
        "70s Smokie, AI Coach Roasts & CV Link Mysteries",
        "https://www.youtube.com/watch?v=W6NAJOboyWA",
        catalog_dir=cat_dir,
        raw_dir=raw_dir,
    )
    assert len(second) == 2
    assert not (raw_dir / "YT — Old Initial Hook Title.webloc").exists()
    new_wl = raw_dir / "YT — 70s Smokie, AI Coach Roasts & CV Link Mysteries.webloc"
    assert new_wl.exists()
    parsed = plistlib.loads(new_wl.read_bytes())
    assert parsed["URL"] == "https://www.youtube.com/watch?v=W6NAJOboyWA"


def test_match_conversations_disambiguates_same_date_and_ignores_non_movie_chats(tmp_path: Path) -> None:
    p1 = tmp_path / "2026-12-17_CV_Link_Opener"
    p2 = tmp_path / "2026-12-12_CV_Link_W_Nina"
    p3 = tmp_path / "2026-12-12_Ceviche_Dinner"
    for p in (p1, p2, p3):
        p.mkdir()
    (p1 / "youtube_metadata.json").write_text(json.dumps({"conversation_ids": ["cid-exact"]}), encoding="utf-8")

    convs = [
        {"id": "cid-exact", "annotations": {"title": "2026-12-17 CV Link Opener post Mexico"}},
        {"id": "cid-nina", "annotations": {"title": "2026-12-12 CV Link with Nina"}},
        {"id": "cid-ceviche", "annotations": {"title": "2026-12-12 Ceviche Dinner Party"}},
        {"id": "cid-medical", "annotations": {"title": "2026-12-17 Dr. Suhaila Visit Transcript"}},
    ]
    matched = match_conversations_to_projects(convs, [p1, p2, p3])
    assert [c["id"] for c in matched["2026-12-17_CV_Link_Opener"]] == ["cid-exact"]
    assert [c["id"] for c in matched["2026-12-12_CV_Link_W_Nina"]] == ["cid-nina"]
    assert [c["id"] for c in matched["2026-12-12_Ceviche_Dinner"]] == ["cid-ceviche"]
