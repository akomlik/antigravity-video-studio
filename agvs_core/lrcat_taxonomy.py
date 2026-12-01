"""
agvs_core/lrcat_taxonomy.py
Read-only SQLite Lightroom Classic (.lrcat) Keyword & Face-Tag Taxonomy Auditor.

CRITICAL SAFETY INVARIANT:
Never mutate `.lrcat` SQLite tables directly from Python! All `.lrcat` SQLite
connections MUST use read-only URI mode (`?mode=ro`) plus `PRAGMA query_only = ON`.
All catalog mutations happen exclusively through the live `lightroom` MCP server tools
(`@mskalski/lightroom-mcp`) while Lightroom Classic is running.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.parse
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import (
    find_active_lightroom_catalog,
    get_studio_root,
    to_studio_relpath,
)

# Russian & Ukrainian Cyrillic -> Latin phonetic transliteration table
_CYRILLIC_TO_LATIN: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "ґ": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "є": "ye",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "і": "i",
    "ї": "yi",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

# Canonical bilingual / diminutive / transliteration equivalences
_CANONICAL_TOKEN_EQUIV: dict[str, str] = {
    "aleksandr": "alexander",
    "aleksander": "alexander",
    "oleksandr": "alexander",
    "alexandr": "alexander",
    "alexander": "alexander",
    "alex": "alexander",
    "sasha": "alexander",
    "aleksey": "alexey",
    "aleksei": "alexey",
    "alexei": "alexey",
    "oleksiy": "alexey",
    "oleksii": "alexey",
    "alexey": "alexey",
    "lesha": "alexey",
    "natasha": "natalia",
    "natalia": "natalia",
    "natalya": "natalia",
    "nataliya": "natalia",
    "nataliia": "natalia",
    "viktor": "victor",
    "victor": "victor",
    "vitya": "victor",
    "nina": "nina",
    "sergey": "sergey",
    "sergei": "sergey",
    "serhiy": "sergey",
    "serhii": "sergey",
    "andrey": "andrey",
    "andrei": "andrey",
    "andriy": "andrey",
    "andrii": "andrey",
    "andrew": "andrey",
    "dmitry": "dmitry",
    "dmitri": "dmitry",
    "dmitriy": "dmitry",
    "dmytro": "dmitry",
    "dima": "dmitry",
    "elena": "elena",
    "olena": "elena",
    "helen": "elena",
    "lena": "elena",
    "yuri": "yuri",
    "yuriy": "yuri",
    "yury": "yuri",
    "iurii": "yuri",
    "mikhail": "mikhail",
    "mykhailo": "mikhail",
    "michael": "mikhail",
    "misha": "mikhail",
    "vladimir": "vladimir",
    "volodymyr": "vladimir",
    "vova": "vladimir",
    "igor": "igor",
    "ihor": "igor",
    "olga": "olga",
    "olha": "olga",
    "tatiana": "tatiana",
    "tatyana": "tatiana",
    "tetiana": "tatiana",
    "tanya": "tatiana",
    "evgeny": "evgeny",
    "evgeniy": "evgeny",
    "yevgeny": "evgeny",
    "yevhen": "evgeny",
    "eugene": "evgeny",
    "zhenya": "evgeny",
    "nikolay": "nikolai",
    "nikolai": "nikolai",
    "mykola": "nikolai",
    "kolya": "nikolai",
    "pavel": "pavel",
    "pavlo": "pavel",
    "paul": "pavel",
    "ekaterina": "ekaterina",
    "kateryna": "ekaterina",
    "katya": "ekaterina",
    "irina": "irina",
    "iryna": "irina",
    "svetlana": "svetlana",
    "svitlana": "svetlana",
    "mallorca": "mallorca",
    "majorca": "mallorca",
    "maiorka": "mallorca",
    "malorka": "mallorca",
}


@dataclass
class KeywordNode:
    id_local: int
    name: str
    full_path: str
    parent_id: Optional[int]
    depth: int
    is_root: bool
    keyword_type: Optional[str]
    include_on_export: bool
    photo_count: int
    subtree_photo_count: int = 0
    face_count: int = 0
    synonyms: list[str] = field(default_factory=list)
    children_ids: list[int] = field(default_factory=list)


def build_readonly_sqlite_uri(lrcat_path: Path | str) -> str:
    """Constructs a strict `?mode=ro` SQLite file URI with safe URL path encoding."""
    raw = str(lrcat_path).strip()
    if not raw or raw == ":memory:":
        raise ValueError("build_readonly_sqlite_uri requires a real .lrcat file path, not ':memory:'.")
    resolved = Path(raw).expanduser().resolve()
    quoted = urllib.parse.quote(str(resolved), safe="/:")
    uri = f"file:{quoted}?mode=ro"
    if "mode=ro" not in uri:
        raise RuntimeError("Safety invariant violation: SQLite URI must contain mode=ro.")
    return uri


def connect_lrcat_readonly(lrcat_path: Path | str) -> sqlite3.Connection:
    """
    Opens a Lightroom Classic `.lrcat` SQLite database strictly in read-only mode (`?mode=ro`).
    Also activates `PRAGMA query_only = ON` so any write attempt raises `sqlite3.OperationalError`.
    """
    uri = build_readonly_sqlite_uri(lrcat_path)
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def _fold_name(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().casefold()


def transliterate_to_latin(text: str) -> str:
    """Transliterates Russian/Ukrainian Cyrillic strings into normalized ASCII Latin."""
    norm = unicodedata.normalize("NFKC", text).strip().casefold()
    out: list[str] = []
    for ch in norm:
        if ch in _CYRILLIC_TO_LATIN:
            out.append(_CYRILLIC_TO_LATIN[ch])
        else:
            decomposed = unicodedata.normalize("NFKD", ch)
            ascii_chars = "".join(c for c in decomposed if not unicodedata.combining(c))
            out.append(ascii_chars)
    return "".join(out)


def phonetic_key(text: str) -> str:
    """Computes a bilingual phonetic/canonical skeleton key for duplicate & transliteration matching."""
    latin = transliterate_to_latin(text)
    tokens = [t for t in re.split(r"[^a-z0-9]+", latin) if t]
    if not tokens:
        return ""
    norm_tokens: list[str] = []
    for tok in tokens:
        if tok in _CANONICAL_TOKEN_EQUIV:
            norm_tokens.append(_CANONICAL_TOKEN_EQUIV[tok])
            continue
        # Normalize common Slavic / English transliteration tail variations
        t = tok
        t = re.sub(r"(iy|ii|yi|yy)$", "y", t)
        t = re.sub(r"tcev$", "tsev", t)
        t = re.sub(r"off$", "ov", t)
        t = re.sub(r"sky$", "skiy", t)
        t = t.replace("ks", "x").replace("kh", "h").replace("ph", "f")
        # Collapse doubled consonants (e.g. filipp -> filip)
        t = re.sub(r"([bcdfghjklmnpqrstvwxz])\1+", r"\1", t)
        norm_tokens.append(_CANONICAL_TOKEN_EQUIV.get(t, t))
    return " ".join(norm_tokens)


def _singularize_en(word: str) -> str:
    w = word.casefold().strip()
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ses", "xes", "zes", "ches", "shes")):
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r[0]) for r in rows}


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _propose_person_target_path(
    node: KeywordNode,
    person_image_ids: set[int],
    nodes_by_id: dict[int, KeywordNode],
    branch_image_index: dict[str, set[int]],
    has_people_root: bool,
    nested_match_path: Optional[str] = None,
) -> tuple[str, str]:
    """
    Infers the best target hierarchy path for an un-nested root `person` / Face tag
    using existing nested matches or photo co-occurrence against catalog branches.
    Returns `(proposed_path, rationale)`.
    """
    if nested_match_path:
        return nested_match_path, "Matches existing nested keyword in catalog"

    # Check photo co-occurrence with existing social/context branches
    best_branch: Optional[str] = None
    best_overlap = 0
    priority_branches = [
        ("Family", "People|Family"),
        ("People|Family", "People|Family"),
        ("Institute", "People|Friends|Institute"),
        ("People|Friends|Institute", "People|Friends|Institute"),
        ("School_39", "People|Friends|School_39"),
        ("Cycling|SJBC|clubmates", "Cycling|SJBC|clubmates"),
        ("Cycling|clubmates", "Cycling|clubmates"),
        ("work|Juniper", "People|Colleagues|Juniper"),
        ("work", "People|Colleagues"),
        ("friends", "People|Friends"),
        ("People|Friends", "People|Friends"),
    ]

    existing_paths_ci = {n.full_path.casefold(): n.full_path for n in nodes_by_id.values()}

    if person_image_ids:
        for raw_branch, canonical_people_branch in priority_branches:
            b_imgs = branch_image_index.get(raw_branch.casefold())
            if not b_imgs:
                continue
            overlap = len(person_image_ids & b_imgs)
            if overlap > best_overlap:
                best_overlap = overlap
                if has_people_root:
                    best_branch = existing_paths_ci.get(
                        canonical_people_branch.casefold(),
                        canonical_people_branch,
                    )
                else:
                    # Preserve existing catalog branch if present, else canonical People|...
                    best_branch = existing_paths_ci.get(raw_branch.casefold(), canonical_people_branch)

    if best_branch and best_overlap > 0:
        return f"{best_branch}|{node.name}", f"Co-occurs on {best_overlap} photo(s) with `{best_branch}`"

    default_parent = "People|Friends" if has_people_root else (
        existing_paths_ci.get("friends") or "People|Friends"
    )
    if default_parent == "friends":
        # Suggest clean hierarchical People|Friends|<Name> while noting existing friends|<Name>
        return f"People|Friends|{node.name}", "Root Face tag (fold under `People|Friends` or `friends`)"
    return f"{default_parent}|{node.name}", f"Root Face tag (fold under `{default_parent}`)"


def audit_connection(conn: sqlite3.Connection, catalog_name: str = "in_memory.lrcat") -> dict[str, Any]:
    """
    Runs the complete read-only Keyword & Face taxonomy audit against an open SQLite connection.
    Enforces `PRAGMA query_only = ON` prior to executing queries.
    """
    t0 = time.perf_counter()
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")

    tables = _existing_tables(conn)
    if "AgLibraryKeyword" not in tables:
        raise ValueError("Database does not contain required Lightroom table 'AgLibraryKeyword'.")

    kw_cols = _table_columns(conn, "AgLibraryKeyword")
    select_kw_cols = [
        "id_local",
        "name",
        "parent",
        "keywordType" if "keywordType" in kw_cols else "NULL AS keywordType",
        "includeOnExport" if "includeOnExport" in kw_cols else "1 AS includeOnExport",
    ]
    raw_kw_rows = conn.execute(f"SELECT {', '.join(select_kw_cols)} FROM AgLibraryKeyword").fetchall()

    # Identify Lightroom's internal nameless root sentinel(s), e.g., id_local=20 (name=NULL, parent=NULL)
    sentinel_ids: set[int] = set()
    raw_keywords: dict[int, dict[str, Any]] = {}
    for r in raw_kw_rows:
        kid = int(r["id_local"])
        kname = r["name"]
        kparent = int(r["parent"]) if r["parent"] is not None else None
        if (kname is None or str(kname).strip() == "") and kparent is None:
            sentinel_ids.add(kid)
            continue
        if kname is None:
            continue
        raw_keywords[kid] = {
            "id_local": kid,
            "name": str(kname).strip(),
            "parent_raw": kparent,
            "keyword_type": str(r["keywordType"]).strip() if r["keywordType"] else None,
            "include_on_export": bool(1 if r["includeOnExport"] is None else int(r["includeOnExport"])),
        }

    # 1. Photo counts per keyword (AgLibraryKeywordImage)
    tag_images: dict[int, set[int]] = defaultdict(set)
    total_keyword_image_links = 0
    if "AgLibraryKeywordImage" in tables:
        for r in conn.execute("SELECT image, tag FROM AgLibraryKeywordImage WHERE tag IS NOT NULL AND image IS NOT NULL"):
            tag_images[int(r["tag"])].add(int(r["image"]))
            total_keyword_image_links += 1

    # 2. Face-region counts per keyword (AgLibraryKeywordFace + optional AgLibraryFace)
    tag_face_counts: dict[int, int] = defaultdict(int)
    tag_face_images: dict[int, set[int]] = defaultdict(set)
    total_face_links = 0
    if "AgLibraryKeywordFace" in tables:
        kf_cols = _table_columns(conn, "AgLibraryKeywordFace")
        reject_filter = "AND COALESCE(kf.userReject, 0) = 0" if "userReject" in kf_cols else ""
        if "AgLibraryFace" in tables:
            f_cols = _table_columns(conn, "AgLibraryFace")
            ignored_filter = "AND COALESCE(f.ignored, 0) = 0" if "ignored" in f_cols else ""
            face_sql = f"""
                SELECT kf.tag, COUNT(*) AS face_cnt, f.image AS image_id
                FROM AgLibraryKeywordFace kf
                LEFT JOIN AgLibraryFace f ON f.id_local = kf.face
                WHERE kf.tag IS NOT NULL {reject_filter} {ignored_filter}
                GROUP BY kf.tag, f.image
            """
            for r in conn.execute(face_sql):
                tid = int(r["tag"])
                cnt = int(r["face_cnt"])
                tag_face_counts[tid] += cnt
                total_face_links += cnt
                if r["image_id"] is not None:
                    tag_face_images[tid].add(int(r["image_id"]))
        else:
            face_sql = f"""
                SELECT kf.tag, COUNT(*) AS face_cnt
                FROM AgLibraryKeywordFace kf
                WHERE kf.tag IS NOT NULL {reject_filter}
                GROUP BY kf.tag
            """
            for r in conn.execute(face_sql):
                tid = int(r["tag"])
                cnt = int(r["face_cnt"])
                tag_face_counts[tid] += cnt
                total_face_links += cnt

    # 3. Synonyms per keyword (AgLibraryKeywordSynonym)
    tag_synonyms: dict[int, list[str]] = defaultdict(list)
    if "AgLibraryKeywordSynonym" in tables:
        for r in conn.execute("SELECT keyword, name FROM AgLibraryKeywordSynonym WHERE keyword IS NOT NULL AND name IS NOT NULL"):
            kid = int(r["keyword"])
            sname = str(r["name"]).strip()
            if sname and sname not in tag_synonyms[kid]:
                tag_synonyms[kid].append(sname)

    # Total catalog photos if Adobe_images exists
    total_catalog_photos: Optional[int] = None
    if "Adobe_images" in tables:
        total_catalog_photos = int(conn.execute("SELECT COUNT(*) FROM Adobe_images").fetchone()[0])

    # 4. Reconstruct Full Hierarchy Tree
    nodes_by_id: dict[int, KeywordNode] = {}
    children_map: dict[Optional[int], list[int]] = defaultdict(list)

    for kid, info in raw_keywords.items():
        p_raw = info["parent_raw"]
        parent_id = None if (p_raw is None or p_raw in sentinel_ids or p_raw not in raw_keywords) else p_raw
        children_map[parent_id].append(kid)

    def _build_path_and_depth(kid: int) -> tuple[str, int, Optional[int]]:
        parts: list[str] = []
        visited: set[int] = set()
        cur: Optional[int] = kid
        while cur is not None and cur in raw_keywords and cur not in visited:
            visited.add(cur)
            parts.append(raw_keywords[cur]["name"])
            p_raw = raw_keywords[cur]["parent_raw"]
            cur = None if (p_raw is None or p_raw in sentinel_ids or p_raw not in raw_keywords) else p_raw
        parts.reverse()
        p_raw_self = raw_keywords[kid]["parent_raw"]
        norm_parent = None if (p_raw_self is None or p_raw_self in sentinel_ids or p_raw_self not in raw_keywords) else p_raw_self
        depth = max(0, len(parts) - 1)
        return "|".join(parts), depth, norm_parent

    for kid, info in raw_keywords.items():
        full_path, depth, parent_id = _build_path_and_depth(kid)
        sorted_children = sorted(children_map.get(kid, []), key=lambda cid: raw_keywords[cid]["name"].casefold())
        nodes_by_id[kid] = KeywordNode(
            id_local=kid,
            name=info["name"],
            full_path=full_path,
            parent_id=parent_id,
            depth=depth,
            is_root=(parent_id is None),
            keyword_type=info["keyword_type"],
            include_on_export=info["include_on_export"],
            photo_count=len(tag_images.get(kid, set())),
            face_count=tag_face_counts.get(kid, 0),
            synonyms=sorted(tag_synonyms.get(kid, []), key=str.casefold),
            children_ids=sorted_children,
        )

    # Compute subtree photo sets bottom-up (union of direct + descendant image IDs + face image IDs)
    memo_subtree_imgs: dict[int, set[int]] = {}

    def _subtree_images(kid: int, stack: frozenset[int] = frozenset()) -> set[int]:
        if kid in memo_subtree_imgs:
            return memo_subtree_imgs[kid]
        if kid in stack:
            return set()
        acc = set(tag_images.get(kid, set())) | set(tag_face_images.get(kid, set()))
        next_stack = stack | {kid}
        for cid in nodes_by_id[kid].children_ids:
            acc |= _subtree_images(cid, next_stack)
        memo_subtree_imgs[kid] = acc
        nodes_by_id[kid].subtree_photo_count = len(acc)
        return acc

    for kid in nodes_by_id:
        _subtree_images(kid)

    branch_image_index: dict[str, set[int]] = {
        n.full_path.casefold(): memo_subtree_imgs[n.id_local]
        for n in nodes_by_id.values()
        if n.children_ids or not n.is_root
    }
    has_people_root = any(n.is_root and n.name.casefold() == "people" for n in nodes_by_id.values())

    # 5. Duplicate & Split Face-Name Detector (exact, case-insensitive & NFKC/NFD collisions)
    by_folded_name: dict[str, list[KeywordNode]] = defaultdict(list)
    for n in nodes_by_id.values():
        by_folded_name[_fold_name(n.name)].append(n)

    duplicate_groups: list[dict[str, Any]] = []
    nested_lookup_by_folded: dict[str, str] = {}

    for folded_name, group in by_folded_name.items():
        nested_in_group = [n for n in group if not n.is_root]
        if nested_in_group:
            best_nested = sorted(
                nested_in_group,
                key=lambda n: (-n.depth, -n.photo_count, -int(n.include_on_export), n.full_path.casefold()),
            )[0]
            nested_lookup_by_folded[folded_name] = best_nested.full_path

        if len(group) < 2:
            continue

        # Canonical node: prefer nested hierarchy over flat root; break ties by depth, photo_count, face_count
        ordered = sorted(
            group,
            key=lambda n: (
                1 if n.is_root else 0,
                -n.depth,
                -(n.photo_count + n.face_count),
                n.full_path.casefold(),
            ),
        )
        canonical = ordered[0]
        redundant = ordered[1:]

        has_person_or_face = any(n.keyword_type == "person" or n.face_count > 0 for n in group)
        has_root = any(n.is_root for n in group)
        has_nested = any(not n.is_root for n in group)
        redundant_has_faces = any(n.face_count > 0 for n in redundant)

        if has_person_or_face and has_root and has_nested:
            category = "split_face_and_hierarchy"
        elif has_root and has_nested:
            category = "flat_vs_nested_keyword"
        else:
            category = "multi_branch_duplicate"

        union_imgs: set[int] = set()
        for n in group:
            union_imgs |= tag_images.get(n.id_local, set()) | tag_face_images.get(n.id_local, set())
        canonical_imgs = tag_images.get(canonical.id_local, set())
        missing_canonical_imgs = union_imgs - canonical_imgs

        consolidation_mode = "hybrid_face_safe" if redundant_has_faces else "mcp_auto"
        duplicate_groups.append(
            {
                "normalized_name": folded_name,
                "display_name": canonical.name,
                "category": category,
                "canonical_id": canonical.id_local,
                "canonical_path": canonical.full_path,
                "consolidation_mode": consolidation_mode,
                "redundant_has_faces": redundant_has_faces,
                "total_distinct_photos": len(union_imgs),
                "photos_missing_canonical": len(missing_canonical_imgs),
                "nodes": [
                    {
                        "id_local": n.id_local,
                        "name": n.name,
                        "full_path": n.full_path,
                        "is_root": n.is_root,
                        "keyword_type": n.keyword_type or "regular",
                        "photo_count": n.photo_count,
                        "face_count": n.face_count,
                        "include_on_export": n.include_on_export,
                    }
                    for n in ordered
                ],
            }
        )

    duplicate_groups.sort(
        key=lambda g: (
            0 if g["category"] == "split_face_and_hierarchy" else 1,
            -g["total_distinct_photos"],
            g["display_name"].casefold(),
        )
    )

    # Index nested nodes by phonetic key for cross-script target proposals
    nested_by_phonetic: dict[str, KeywordNode] = {}
    for n in nodes_by_id.values():
        if not n.is_root:
            pk = phonetic_key(n.name)
            if pk and pk not in nested_by_phonetic:
                nested_by_phonetic[pk] = n

    # 6. Un-nested Root-Level Person / Face Tags
    unnested_root_person_tags: list[dict[str, Any]] = []
    for n in nodes_by_id.values():
        if n.is_root and (n.keyword_type == "person" or n.face_count > 0) and not n.children_ids:
            folded = _fold_name(n.name)
            nested_match = nested_lookup_by_folded.get(folded)
            if not nested_match:
                pk = phonetic_key(n.name)
                if pk and pk in nested_by_phonetic:
                    nested_match = nested_by_phonetic[pk].full_path

            p_imgs = tag_images.get(n.id_local, set()) | tag_face_images.get(n.id_local, set())
            proposed_path, rationale = _propose_person_target_path(
                node=n,
                person_image_ids=p_imgs,
                nodes_by_id=nodes_by_id,
                branch_image_index=branch_image_index,
                has_people_root=has_people_root,
                nested_match_path=nested_match,
            )
            unnested_root_person_tags.append(
                {
                    "id_local": n.id_local,
                    "name": n.name,
                    "full_path": n.full_path,
                    "keyword_type": n.keyword_type or "regular",
                    "photo_count": n.photo_count,
                    "face_count": n.face_count,
                    "distinct_media_count": len(p_imgs),
                    "has_nested_duplicate": nested_match is not None,
                    "proposed_target_path": proposed_path,
                    "rationale": rationale,
                    "action": (
                        "ui_drag_to_preserve_faces"
                        if n.face_count > 0 and not nested_match
                        else ("mcp_tag_canonical_and_keep_or_merge_faces" if n.face_count > 0 else "mcp_consolidate")
                    ),
                }
            )

    unnested_root_person_tags.sort(
        key=lambda item: (-int(item["has_nested_duplicate"]), -item["distinct_media_count"], item["name"].casefold())
    )

    # 7. Near-Duplicate & Bilingual / Transliteration / Punctuation / Stem Candidates
    near_duplicate_candidates: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    all_nodes = sorted(nodes_by_id.values(), key=lambda x: x.id_local)

    def _add_candidate(a: KeywordNode, b: KeywordNode, kind: str, detail: str) -> None:
        if _fold_name(a.name) == _fold_name(b.name):
            return
        pair = (min(a.id_local, b.id_local), max(a.id_local, b.id_local))
        if pair in seen_pairs:
            return
        seen_pairs.add(pair)
        # Prefer nested / higher photo count as primary target
        primary, secondary = (
            (a, b)
            if (not a.is_root and b.is_root) or (a.is_root == b.is_root and (a.photo_count + a.face_count) >= (b.photo_count + b.face_count))
            else (b, a)
        )
        near_duplicate_candidates.append(
            {
                "match_type": kind,
                "reason": detail,
                "primary_id": primary.id_local,
                "primary_path": primary.full_path,
                "primary_photos": primary.photo_count,
                "primary_faces": primary.face_count,
                "secondary_id": secondary.id_local,
                "secondary_path": secondary.full_path,
                "secondary_photos": secondary.photo_count,
                "secondary_faces": secondary.face_count,
            }
        )

    # 7a. Existing synonym collisions
    synonym_owner: dict[str, list[KeywordNode]] = defaultdict(list)
    for n in all_nodes:
        for syn in n.synonyms:
            synonym_owner[syn.casefold()].append(n)
    for n in all_nodes:
        for owner in synonym_owner.get(n.name.casefold(), []):
            if owner.id_local != n.id_local:
                _add_candidate(owner, n, "synonym_collision", f"`{n.name}` already exists as a synonym on `{owner.full_path}`")

    # 7b. Punctuation / hyphen / underscore / spacing variants
    by_alnum: dict[str, list[KeywordNode]] = defaultdict(list)
    for n in all_nodes:
        alnum_key = re.sub(r"[\s_\-./]+", "", n.name.casefold())
        if len(alnum_key) >= 3:
            by_alnum[alnum_key].append(n)
    for group in by_alnum.values():
        if len(group) >= 2:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    _add_candidate(group[i], group[j], "punctuation_or_spacing", "Identical after stripping spaces/hyphens/underscores")

    # 7c. Bilingual Cyrillic <-> Latin & phonetic / given-name variants
    by_phonetic: dict[str, list[KeywordNode]] = defaultdict(list)
    for n in all_nodes:
        pk = phonetic_key(n.name)
        if len(pk) >= 3:
            by_phonetic[pk].append(n)
    for pk, group in by_phonetic.items():
        if len(group) >= 2:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    a, b = group[i], group[j]
                    cross_script = _has_cyrillic(a.name) != _has_cyrillic(b.name)
                    kind = "bilingual_transliteration" if cross_script else "phonetic_or_spelling_variant"
                    detail = (
                        f"Bilingual Cyrillic/Latin match (`{pk}`)"
                        if cross_script
                        else f"Phonetic/transliteration match (`{pk}`)"
                    )
                    _add_candidate(a, b, kind, detail)

    # 7d. Person surname + canonical given-name fuzzy match (e.g. slight surname transliteration diff)
    person_nodes = [n for n in all_nodes if n.keyword_type == "person" or n.face_count > 0]
    by_first_token: dict[str, list[tuple[KeywordNode, list[str]]]] = defaultdict(list)
    for pn in person_nodes:
        ptoks = phonetic_key(pn.name).split()
        if len(ptoks) >= 2:
            by_first_token[ptoks[0]].append((pn, ptoks))
    for first_tok, items in by_first_token.items():
        if len(items) < 2:
            continue
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                na, ta = items[i]
                nb, tb = items[j]
                if len(ta) == len(tb) and len(ta[-1]) >= 4 and len(tb[-1]) >= 4:
                    ratio = SequenceMatcher(None, ta[-1], tb[-1]).ratio()
                    if ratio >= 0.84:
                        cross_script = _has_cyrillic(na.name) != _has_cyrillic(nb.name)
                        _add_candidate(
                            na,
                            nb,
                            "bilingual_transliteration" if cross_script else "person_name_spelling",
                            f"Matching given name `{first_tok}` + close surname (`{ta[-1]}` ~ `{tb[-1]}`, {ratio:.2f})",
                        )

    # 7e. Singular / plural & close stem variants on non-person topical keywords
    non_person_nodes = [n for n in all_nodes if n.keyword_type != "person" and n.face_count == 0]
    by_singular: dict[str, list[KeywordNode]] = defaultdict(list)
    for n in non_person_nodes:
        words = [w for w in re.split(r"[\s_\-]+", n.name.casefold()) if w]
        if words:
            sing_key = " ".join(_singularize_en(w) for w in words)
            if len(sing_key) >= 3:
                by_singular[sing_key].append(n)
    for group in by_singular.values():
        if len(group) >= 2:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    _add_candidate(group[i], group[j], "singular_plural", "Singular/plural variant")

    near_duplicate_candidates.sort(
        key=lambda c: (
            0 if c["match_type"] in ("bilingual_transliteration", "synonym_collision") else 1,
            -(c["primary_photos"] + c["secondary_photos"] + c["primary_faces"] + c["secondary_faces"]),
            c["primary_path"].casefold(),
        )
    )

    # 8. Orphan & Zero-Photo Tags (0 direct photos and 0 face regions)
    orphan_zero_photo_tags: list[dict[str, Any]] = []
    for n in sorted(all_nodes, key=lambda x: x.full_path.casefold()):
        if n.photo_count == 0 and n.face_count == 0:
            is_active_container = len(n.children_ids) > 0 and n.subtree_photo_count > 0
            orphan_zero_photo_tags.append(
                {
                    "id_local": n.id_local,
                    "name": n.name,
                    "full_path": n.full_path,
                    "keyword_type": n.keyword_type or "regular",
                    "children_count": len(n.children_ids),
                    "subtree_photo_count": n.subtree_photo_count,
                    "is_hierarchy_container": is_active_container,
                    "is_true_orphan": not is_active_container,
                }
            )

    # 9. Hierarchy Tree Summary (root branches + nested structure)
    root_nodes = sorted([n for n in all_nodes if n.is_root], key=lambda x: (-len(x.children_ids), -x.subtree_photo_count, x.name.casefold()))

    def _serialize_tree(kid: int) -> dict[str, Any]:
        n = nodes_by_id[kid]
        return {
            "id_local": n.id_local,
            "name": n.name,
            "full_path": n.full_path,
            "keyword_type": n.keyword_type or "regular",
            "include_on_export": n.include_on_export,
            "photo_count": n.photo_count,
            "subtree_photo_count": n.subtree_photo_count,
            "face_count": n.face_count,
            "synonyms": n.synonyms,
            "children": [_serialize_tree(cid) for cid in n.children_ids],
        }

    hierarchy_tree = [_serialize_tree(rn.id_local) for rn in root_nodes]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    true_orphans = [o for o in orphan_zero_photo_tags if o["is_true_orphan"]]
    container_only = [o for o in orphan_zero_photo_tags if o["is_hierarchy_container"]]

    return {
        "catalog_name": catalog_name,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "audit_elapsed_ms": elapsed_ms,
        "summary": {
            "total_catalog_photos": total_catalog_photos,
            "total_keywords": len(all_nodes),
            "root_level_keywords": len(root_nodes),
            "nested_keywords": len(all_nodes) - len(root_nodes),
            "person_keywords": sum(1 for n in all_nodes if n.keyword_type == "person"),
            "regular_keywords": sum(1 for n in all_nodes if n.keyword_type != "person"),
            "total_keyword_image_links": total_keyword_image_links,
            "total_face_region_links": total_face_links,
            "total_synonyms": sum(len(n.synonyms) for n in all_nodes),
            "duplicate_group_count": len(duplicate_groups),
            "split_face_hierarchy_count": sum(1 for g in duplicate_groups if g["category"] == "split_face_and_hierarchy"),
            "unnested_root_person_count": len(unnested_root_person_tags),
            "near_duplicate_candidate_count": len(near_duplicate_candidates),
            "zero_photo_tag_count": len(orphan_zero_photo_tags),
            "true_orphan_tag_count": len(true_orphans),
            "container_zero_direct_count": len(container_only),
        },
        "nodes": [asdict(n) for n in sorted(all_nodes, key=lambda x: x.full_path.casefold())],
        "hierarchy_tree": hierarchy_tree,
        "duplicate_groups": duplicate_groups,
        "unnested_root_person_tags": unnested_root_person_tags,
        "near_duplicate_candidates": near_duplicate_candidates,
        "orphan_zero_photo_tags": orphan_zero_photo_tags,
    }


def render_taxonomy_markdown_report(report: dict[str, Any], top_n: int = 50) -> str:
    """Renders the structured Markdown Taxonomy Health Report."""
    s = report["summary"]
    lines: list[str] = [
        f"# Lightroom Classic Keyword & Face Taxonomy Health Report (`{report['catalog_name']}`)",
        "",
        f"- **Generated:** `{report['generated_at']}` (read-only `?mode=ro` SQLite scan in **{report['audit_elapsed_ms']} ms**)",
        f"- **Catalog Photos:** `{s['total_catalog_photos'] if s['total_catalog_photos'] is not None else 'N/A'}`",
        f"- **Total Keywords:** `{s['total_keywords']}` (`{s['person_keywords']}` `person`/Face tags, `{s['regular_keywords']}` topical/hierarchy tags; `{s['total_synonyms']}` synonyms)",
        f"- **Exact / Split Duplicate Groups:** `{s['duplicate_group_count']}` (`{s['split_face_hierarchy_count']}` split Root-Face vs. Nested-Hierarchy pairs)",
        f"- **Un-nested Root Person/Face Tags:** `{s['unnested_root_person_count']}`",
        f"- **Near-Duplicate / Bilingual / Variant Candidates:** `{s['near_duplicate_candidate_count']}`",
        f"- **Zero-Photo Tags:** `{s['zero_photo_tag_count']}` (`{s['true_orphan_tag_count']}` true leaf/empty orphans, `{s['container_zero_direct_count']}` active hierarchy containers)",
        "",
        "> [!IMPORTANT]",
        "> **Hybrid Safety Rule:** Never mutate `.lrcat` tables via SQL. Execute approved keyword consolidations through the live `lightroom` MCP server (`set_keywords`, `rename_keyword`, `remove_keyword_subtree`, `undo_last_step`). For root `person` tags with `face_count > 0`, right-click your top-level `People` folder once in Lightroom Classic -> *\"Put New Person Keywords Inside This Keyword\"*, and drag Face-linked root tags into parent folders if you want to preserve `AgLibraryFace` bounding boxes while nesting.",
        "",
        "---",
        "",
        "## 1. Hierarchy Tree Map (Top-Level Branches & Containers)",
        "",
        "| Hierarchy Branch (`full_path`) | Direct Photos | Subtree Photos | Direct Children | Exported | Synonyms |",
        "| :--- | ---: | ---: | ---: | :---: | :--- |",
    ]

    container_nodes = [
        n
        for n in report["nodes"]
        if len(n["children_ids"]) > 0 or (n["is_root"] and n["keyword_type"] != "person" and n["photo_count"] >= 10)
    ]
    container_nodes.sort(key=lambda n: (n["full_path"].casefold(),))
    for n in container_nodes[:top_n]:
        syns = ", ".join(n["synonyms"]) if n["synonyms"] else "—"
        exp = "Yes" if n["include_on_export"] else "No"
        lines.append(
            f"| `{n['full_path']}` | {n['photo_count']} | {n['subtree_photo_count']} | {len(n['children_ids'])} | {exp} | {syns} |"
        )
    if len(container_nodes) > top_n:
        lines.append(f"| *... ({len(container_nodes) - top_n} more branches)* | | | | | |")

    # Section 2a: Duplicate & Split Face-Name Pairs
    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Duplicate & Split Face-Name Detector",
            "",
            "### 2A. Exact / Case-Insensitive Duplicate & Split Pairs",
            "",
        ]
    )
    if not report["duplicate_groups"]:
        lines.append("*No exact or split duplicate keyword names detected.*")
    else:
        lines.extend(
            [
                "| Name | Category | Canonical Target Path | Redundant Node(s) (Photos / Faces) | Missing Canonical | Mode |",
                "| :--- | :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for g in report["duplicate_groups"][:top_n]:
            c_node = next(n for n in g["nodes"] if n["id_local"] == g["canonical_id"])
            others = [n for n in g["nodes"] if n["id_local"] != g["canonical_id"]]
            other_desc = "; ".join(
                f"`{o['full_path']}` ({o['keyword_type']}, {o['photo_count']}p / {o['face_count']}f)"
                for o in others
            )
            lines.append(
                f"| **{g['display_name']}** | `{g['category']}` | `{c_node['full_path']}` ({c_node['photo_count']}p / {c_node['face_count']}f) | {other_desc} | {g['photos_missing_canonical']} | `{g['consolidation_mode']}` |"
            )

    # Section 2b: Un-nested Root Person / Face Tags
    lines.extend(
        [
            "",
            "### 2B. Un-nested Root-Level Person / Face Tags",
            "",
        ]
    )
    if not report["unnested_root_person_tags"]:
        lines.append("*No un-nested root-level `person` or Face tags detected.*")
    else:
        lines.extend(
            [
                "| Root Person Tag | Photos (`KeywordImage`) | Face Boxes (`KeywordFace`) | Proposed Target Hierarchy Path | Rationale / Recommended Action |",
                "| :--- | ---: | ---: | :--- | :--- |",
            ]
        )
        for p in report["unnested_root_person_tags"][:top_n]:
            lines.append(
                f"| `{p['name']}` | {p['photo_count']} | {p['face_count']} | `{p['proposed_target_path']}` | {p['rationale']} (`{p['action']}`) |"
            )
        if len(report["unnested_root_person_tags"]) > top_n:
            lines.append(
                f"\n*Showing top {top_n} of {len(report['unnested_root_person_tags'])} un-nested root person tags (sorted by duplicate match & photo count).*"
            )

    # Section 3: Near-Duplicate & Bilingual / Transliteration Candidates
    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Near-Duplicate, Bilingual & Variant Candidates",
            "",
        ]
    )
    if not report["near_duplicate_candidates"]:
        lines.append("*No near-duplicate or bilingual transliteration candidates detected.*")
    else:
        lines.extend(
            [
                "| Match Type | Primary Keyword (`Photos` / `Faces`) | Candidate Variant (`Photos` / `Faces`) | Reason |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for c in report["near_duplicate_candidates"][:top_n]:
            lines.append(
                f"| `{c['match_type']}` | `{c['primary_path']}` ({c['primary_photos']}p / {c['primary_faces']}f) | `{c['secondary_path']}` ({c['secondary_photos']}p / {c['secondary_faces']}f) | {c['reason']} |"
            )
        if len(report["near_duplicate_candidates"]) > top_n:
            lines.append(
                f"\n*Showing top {top_n} of {len(report['near_duplicate_candidates'])} near-duplicate candidates.*"
            )

    # Section 4: Orphan & Zero-Photo Tags
    lines.extend(
        [
            "",
            "---",
            "",
            "## 4. Orphan & Zero-Photo Tags (`0` Direct Photos & `0` Face Regions)",
            "",
        ]
    )
    true_orphans = [o for o in report["orphan_zero_photo_tags"] if o["is_true_orphan"]]
    containers = [o for o in report["orphan_zero_photo_tags"] if o["is_hierarchy_container"]]

    if not true_orphans and not containers:
        lines.append("*No zero-photo or orphan tags detected.*")
    else:
        if true_orphans:
            lines.extend(
                [
                    f"### 4A. True Orphan Tags (`{len(true_orphans)}` tags with 0 photos, 0 faces, and 0 tagged descendants)",
                    "",
                    "| Keyword Path | Type | Children |",
                    "| :--- | :--- | ---: |",
                ]
            )
            for o in true_orphans[:top_n]:
                lines.append(f"| `{o['full_path']}` | `{o['keyword_type']}` | {o['children_count']} |")
            if len(true_orphans) > top_n:
                lines.append(f"\n*Showing first {top_n} of {len(true_orphans)} true orphan tags.*")

        if containers:
            lines.extend(
                [
                    "",
                    f"### 4B. Structural Hierarchy Containers (`{len(containers)}` parent folders with 0 direct photos — Keep!)",
                    "",
                    "| Container Path | Children | Subtree Photos |",
                    "| :--- | ---: | ---: |",
                ]
            )
            for c in containers[:25]:
                lines.append(f"| `{c['full_path']}` | {c['children_count']} | {c['subtree_photo_count']} |")

    lines.append("")
    return "\n".join(lines)


def audit_catalog(
    lrcat_path: Optional[Path | str] = None,
    out_md: Optional[Path | str] = None,
    out_json: Optional[Path | str] = None,
    top_n: int = 50,
) -> dict[str, Any]:
    """
    Opens the active (or specified) Lightroom `.lrcat` catalog strictly in read-only URI mode,
    computes the full taxonomy audit, and writes `00_Archive_Indexes/lr_keyword_audit_report.md`.
    """
    resolved_lrcat: Optional[Path] = None
    if lrcat_path:
        resolved_lrcat = Path(lrcat_path).expanduser().resolve()
    else:
        active = find_active_lightroom_catalog()
        if active:
            resolved_lrcat = active[0]

    if not resolved_lrcat or not resolved_lrcat.exists():
        raise FileNotFoundError(
            "No Lightroom Classic .lrcat file found. Configure 'lightroom_catalog_dir' in studio.conf or pass --lrcat."
        )

    conn = connect_lrcat_readonly(resolved_lrcat)
    try:
        report = audit_connection(conn, catalog_name=resolved_lrcat.name)
    finally:
        conn.close()

    md_target = (
        Path(out_md).expanduser().resolve()
        if out_md
        else (get_studio_root() / "00_Archive_Indexes" / "lr_keyword_audit_report.md")
    )
    md_target.parent.mkdir(parents=True, exist_ok=True)
    md_text = render_taxonomy_markdown_report(report, top_n=top_n)
    md_target.write_text(md_text, encoding="utf-8")
    report["report_md_relpath"] = to_studio_relpath(md_target)

    if out_json:
        json_target = Path(out_json).expanduser().resolve()
        json_target.parent.mkdir(parents=True, exist_ok=True)
        json_target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        report["report_json_relpath"] = to_studio_relpath(json_target)

    return report


def audit_lr_keywords_cli_main(argv: Optional[list[str]] = None) -> None:
    """CLI entrypoint for `.agents/skills/lr-organize/scripts/audit_lr_keywords.py`."""
    p = argparse.ArgumentParser(description="Read-only Lightroom Classic (.lrcat) Keyword & Face Taxonomy Auditor")
    p.add_argument("--lrcat", help="Optional path to .lrcat (defaults to active catalog in studio.conf)")
    p.add_argument(
        "--out-md",
        default=str(get_studio_root() / "00_Archive_Indexes/lr_keyword_audit_report.md"),
        help="Markdown report output path",
    )
    p.add_argument("--out-json", help="Optional JSON report output path")
    p.add_argument("--top", type=int, default=50, help="Max rows per report table (default: 50)")
    args = p.parse_args(argv)

    try:
        report = audit_catalog(
            lrcat_path=args.lrcat,
            out_md=args.out_md,
            out_json=args.out_json,
            top_n=args.top,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    s = report["summary"]
    print(
        f"Audited '{report['catalog_name']}' in {report['audit_elapsed_ms']} ms "
        f"({s['total_keywords']} keywords across {s['total_catalog_photos']} photos)."
    )
    print(f"  - Duplicate / Split Face+Keyword groups : {s['duplicate_group_count']} ({s['split_face_hierarchy_count']} split Face pairs)")
    print(f"  - Un-nested root Person/Face tags       : {s['unnested_root_person_count']}")
    print(f"  - Near-duplicate / Bilingual candidates : {s['near_duplicate_candidate_count']}")
    print(f"  - True orphan (0-photo, 0-face) tags    : {s['true_orphan_tag_count']} (+ {s['container_zero_direct_count']} containers)")
    print(f"  - Report written to                     : {report['report_md_relpath']}")
