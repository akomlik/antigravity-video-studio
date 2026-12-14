"""
agvs_core/epidemic_sound.py
Official Epidemic Sound MCP (`https://www.epidemicsound.com/a/mcp-service/mcp`) client,
acoustic external-song matcher (`SearchExternalReferences` -> `SearchRecordings`),
track + stem downloader (`03_Audio_Library/01_Curated_BGM/`), past-project non-reuse filter,
and Stdio-to-Streamable-HTTP MCP proxy (`--mcp-stdio`) for Antigravity `mcp_config.json`.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from agvs_core.config import (
    STUDIO_ROOT,
    get_bgm_root,
    get_epidemic_sound_api_key,
    get_project_catalog_root,
)

EPIDEMIC_MCP_URL = "https://www.epidemicsound.com/a/mcp-service/mcp"
VALID_BGM_CATEGORIES: tuple[str, ...] = (
    "01_Rolling_Cadence",
    "02_Scenic_Wonder",
    "03_Punchy_Climbs",
    "04_Warm_Social_And_Retro",
    "05_Short_Transitions",
)

CONTENT_ID_GLOBAL_BLOCK_ARTISTS: tuple[str, ...] = (
    "ac/dc",
    "acdc",
    "led zeppelin",
    "eagles",
    "don henley",
    "the beatles",
    "beatles",
    "pink floyd",
    "metallica",
    "prince",
)


class ContentIdGlobalBlockError(ValueError):
    """Raised when a BGM track matches a known YouTube Content ID Global-Block artist."""


def match_content_id_global_block_artist(text_or_path: str) -> str | None:
    """
    Return the matched canonical artist from `CONTENT_ID_GLOBAL_BLOCK_ARTISTS` if `text_or_path`
    references a globally blocking artist, or `None` if safelisted / benign (e.g. Deep Purple, ES tracks).
    """
    raw = str(text_or_path or "").strip()
    if not raw:
        return None
    low = raw.lower().replace("\\", "/")
    # Safelisted curated broadcast library tracks (Epidemic Sound / CreatorMix) are never Content ID blocked
    if "01_curated_bgm" in low or "_es_" in low or "creatormix" in low:
        return None
    if re.search(r"(?<![a-z0-9])ac\s*[/_\-]\s*dc(?![a-z0-9])", low):
        return "ac/dc"

    tokens = re.findall(r"[a-z0-9]+", low)
    if not tokens:
        return None

    joined_compact = set(tokens)
    for artist in CONTENT_ID_GLOBAL_BLOCK_ARTISTS:
        art_tokens = re.findall(r"[a-z0-9]+", artist.lower())
        if not art_tokens:
            continue
        n = len(art_tokens)
        for idx in range(len(tokens) - n + 1):
            if tokens[idx : idx + n] == art_tokens:
                return artist
        compact = "".join(art_tokens)
        if len(art_tokens) > 1 and compact in joined_compact:
            return artist
    return None


def assert_no_content_id_global_block(text_or_path: str, context: str = "") -> None:
    """Raise `ContentIdGlobalBlockError` if `text_or_path` belongs to `CONTENT_ID_GLOBAL_BLOCK_ARTISTS`."""
    hit = match_content_id_global_block_artist(text_or_path)
    if hit:
        ctx_prefix = f"[{context}] " if context else ""
        raise ContentIdGlobalBlockError(
            f"{ctx_prefix}YouTube Content ID Global-Block Artist Violation: '{text_or_path}' matches "
            f"globally blocking artist '{hit}'. Substitute an acoustically matched Epidemic Sound track "
            "via `agvs_core.epidemic_sound --similar`."
        )


def _camel_slug(text: str, max_len: int = 28) -> str:
    words = re.findall(r"[A-Za-z0-9]+", text or "")
    if not words:
        return "Track"
    out = "".join(w[:1].upper() + w[1:] for w in words)
    return out[:max_len]


def collect_used_bgm_identifiers(
    exclude_project: str | None = None,
    studio_root: Path | None = None,
) -> set[str]:
    """
    Scan all past projects under `04_Project_Catalog/` (`timeline_spec.json`, `Storyboard.md`, `.fcproj`)
    to build a normalized set of previously used track filenames and titles (Zero Music Reuse Law).
    """
    used: set[str] = set()
    cat_root = (Path(studio_root) / "04_Project_Catalog") if studio_root is not None else get_project_catalog_root()
    if not cat_root.exists():
        return used

    for spec_path in cat_root.glob("*/*/timeline_spec.json"):
        proj_name = spec_path.parent.name
        if exclude_project and proj_name == exclude_project:
            continue
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        candidates: list[str] = []
        if spec.get("bgm_track"):
            candidates.append(str(spec["bgm_track"]))
        for bt in spec.get("bgm_tracks") or []:
            if isinstance(bt, dict) and bt.get("file"):
                candidates.append(str(bt["file"]))
        for raw in candidates:
            raw_norm = raw.replace("\\", "/")
            p_raw = Path(raw_norm)
            name = p_raw.name
            used.add(name.lower())
            stem = p_raw.stem
            used.add(stem.lower())
            stripped_title = re.sub(r"^\d+[\s._-]+", "", stem).strip()
            title_alnum = re.sub(r"[^a-z0-9]", "", stripped_title.lower())
            if raw_norm.lower().startswith("personal_music/") and len(p_raw.parts) >= 4:
                art_alnum = re.sub(r"[^a-z0-9]", "", p_raw.parts[1].lower())
                if art_alnum and title_alnum:
                    used.add(f"{art_alnum}::{title_alnum}")
            elif "_-_" in stem:
                a_part, t_part = stem.split("_-_", 1)
                art_alnum = re.sub(r"[^a-z0-9]", "", a_part.lower())
                t_alnum = re.sub(r"[^a-z0-9]", "", t_part.lower())
                if art_alnum and t_alnum:
                    used.add(f"{art_alnum}::{t_alnum}")
            # Also extract core title token from `[BPM]bpm_[Mood]_[Title]_[Artist]`
            parts = stem.split("_")
            if len(parts) >= 3 and parts[0].lower().endswith("bpm"):
                used.add(re.sub(r"[^a-z0-9]", "", parts[2].lower()))
    return used


class EpidemicSoundMCPClient:
    """Lightweight Streamable-HTTP MCP client for Epidemic Sound (`v1.20+`)."""

    def __init__(self, api_key: str | None = None, endpoint: str = EPIDEMIC_MCP_URL) -> None:
        resolved = (api_key or get_epidemic_sound_api_key() or "").strip()
        if not resolved:
            raise RuntimeError(
                "Missing EPIDEMIC_SOUND_MCP_API_KEY. Ensure `envvar:EPIDEMIC_SOUND_MCP_API_KEY` "
                "is saved in 1Password (`Private` vault) and loaded via direnv."
            )
        self._api_key = resolved
        self._endpoint = endpoint
        self._session_id: str | None = None
        self._req_id = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def raw_post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        req = urllib.request.Request(
            self._endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if sid:
                self._session_id = sid
            ct = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read().decode("utf-8", errors="replace").strip()
            if not body:
                return None
            if "text/event-stream" in ct or body.startswith("data:"):
                last_json: dict[str, Any] | None = None
                for line in body.splitlines():
                    if line.startswith("data:"):
                        chunk = line[5:].strip()
                        if chunk:
                            last_json = json.loads(chunk)
                return last_json
            return json.loads(body)

    def ensure_initialized(self) -> None:
        if self._session_id is not None:
            return
        self.raw_post({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "antigravity-video-studio", "version": "3.0.0"},
            },
        })
        try:
            self.raw_post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            pass

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.ensure_initialized()
        for attempt in range(4):
            res = self.raw_post({
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }) or {}
            if "error" in res:
                raise RuntimeError(f"Epidemic Sound MCP error on {name}: {res['error']}")
            result = res.get("result") or {}
            is_err = bool(result.get("isError"))
            content = result.get("content") or []
            texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
            joined = "\n".join(texts).strip()
            parsed: Any = joined
            if joined.startswith(("{", "[")):
                try:
                    parsed = json.loads(joined)
                except Exception:
                    parsed = joined

            # Handle Epidemic Sound RETRY_LATER backoff (e.g., Spotify external reference hydration)
            blob_str = json.dumps(parsed) if not isinstance(parsed, str) else parsed
            if ("RETRY_LATER" in blob_str) and attempt < 3:
                wait_s = 3.0
                m = re.search(r'"retryAfterSeconds"\s*:\s*(\d+(?:\.\d+)?)', blob_str)
                if m:
                    wait_s = min(12.0, max(1.5, float(m.group(1))))
                time.sleep(wait_s)
                continue

            if is_err:
                raise RuntimeError(f"Epidemic Sound tool {name} returned error: {joined[:600]}")
            return parsed
        raise RuntimeError(f"Epidemic Sound tool {name} timed out after RETRY_LATER retries.")

    def search_external_references(self, term: str, first: int = 5) -> list[dict[str, Any]]:
        data = self.call_tool("SearchExternalReferences", {"term": term, "first": first})
        if isinstance(data, dict):
            inner = data.get("data") if isinstance(data.get("data"), dict) else data
            conn = inner.get("recordingsExternalReferences") or inner
            if isinstance(conn, dict) and isinstance(conn.get("nodes"), list):
                return conn["nodes"]
        return data if isinstance(data, list) else [data]

    def search_recordings(
        self,
        *,
        term: str | None = None,
        topic: str | None = None,
        spotify_track_id: str | None = None,
        bpm_min: int | None = None,
        bpm_max: int | None = None,
        dur_min_s: int | None = None,
        dur_max_s: int | None = None,
        vocals: bool | None = False,
        genres: list[str] | None = None,
        moods: list[str] | None = None,
        instruments: list[str] | None = None,
        sort_by: str = "RELEVANCE",
        first: int = 12,
        exclude_used: bool = True,
        exclude_project: str | None = None,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] | None = None
        if spotify_track_id:
            query = {"externalID": {"type": "SPOTIFY_TRACK", "id": spotify_track_id}}
        elif topic:
            query = {"topic": topic}
        elif term:
            query = {"term": term}

        flt: dict[str, Any] = {}
        if bpm_min is not None or bpm_max is not None:
            flt["bpm"] = {"min": bpm_min, "max": bpm_max}
        if dur_min_s is not None or dur_max_s is not None:
            flt["duration"] = {
                "min": int(dur_min_s * 1000) if dur_min_s is not None else None,
                "max": int(dur_max_s * 1000) if dur_max_s is not None else None,
            }
        if vocals is not None:
            flt["vocals"] = bool(vocals)
        if genres:
            flt["taxonomySlugs"] = {"matchType": "ANY", "values": genres}
        if moods:
            flt["moodSlugs"] = {"matchType": "ANY", "values": moods}
        if instruments:
            flt["featuredInstrumentSlugs"] = {"matchType": "ANY", "values": instruments}

        args: dict[str, Any] = {"first": first}
        if query:
            args["query"] = query
        if flt:
            args["filter"] = flt
        if sort_by and not spotify_track_id:
            args["sort"] = {"by": sort_by, "order": "DESCENDING"}

        raw = self.call_tool("SearchRecordings", args)
        nodes = _extract_recording_nodes(raw)
        if not exclude_used:
            return nodes

        used = collect_used_bgm_identifiers(exclude_project=exclude_project)
        fresh: list[dict[str, Any]] = []
        for rec in nodes:
            title_norm = re.sub(r"[^a-z0-9]", "", str(rec.get("title", "")).lower())
            if title_norm and title_norm in used:
                continue
            fresh.append(rec)
        return fresh

    def search_similar_to_external_song(
        self,
        song_query: str,
        *,
        vocals: bool | None = False,
        bpm_min: int | None = None,
        bpm_max: int | None = None,
        dur_min_s: int | None = 90,
        dur_max_s: int | None = 300,
        first: int = 12,
        exclude_project: str | None = None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        refs = self.search_external_references(song_query, first=5)
        best_ref: dict[str, Any] | None = None
        spotify_id: str | None = None
        for r in refs:
            if not isinstance(r, dict):
                continue
            cand = r.get("externalReference") if isinstance(r.get("externalReference"), dict) else r
            sid = cand.get("id") or cand.get("externalId") or cand.get("spotifyTrackId")
            if sid:
                best_ref = cand
                spotify_id = str(sid)
                break
        if not spotify_id:
            return None, []

        tracks = self.search_recordings(
            spotify_track_id=spotify_id,
            vocals=vocals,
            bpm_min=bpm_min,
            bpm_max=bpm_max,
            dur_min_s=dur_min_s,
            dur_max_s=dur_max_s,
            first=first,
            exclude_used=True,
            exclude_project=exclude_project,
        )
        return best_ref, tracks

    def download_recording(
        self,
        recording_id: str,
        *,
        category: str = "03_Punchy_Climbs",
        file_type: str = "MP3",
        stem_type: str = "FULL",
        save_stems: bool = False,
        metadata_hint: dict[str, Any] | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        if category not in VALID_BGM_CATEGORIES:
            raise ValueError(f"Invalid category {category!r}; choose from {VALID_BGM_CATEGORIES}")

        rec_meta = metadata_hint or self._lookup_recording_meta(recording_id)
        bpm = int(rec_meta.get("bpm") or 120)
        title = str(rec_meta.get("title") or recording_id[:8])
        artist = str(rec_meta.get("artist") or "EpidemicSound")
        mood = str(rec_meta.get("mood") or "RockGroove")
        dur_s = round(float(rec_meta.get("duration_s") or 0.0), 1)

        ext = "wav" if file_type.upper() == "WAV" else "mp3"
        stem_suffix = "" if stem_type.upper() == "FULL" else f"_{stem_type.upper()}"
        fname = f"{bpm:03d}bpm_{_camel_slug(mood, 16)}_{_camel_slug(title, 26)}_ES_{_camel_slug(artist, 20)}{stem_suffix}.{ext}"

        bgm_root = get_bgm_root()
        target_dir = bgm_root / category
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / fname

        dl = self.call_tool(
            "DownloadRecording",
            {"id": recording_id, "options": {"fileType": file_type.upper(), "stemType": stem_type.upper()}},
        )
        dl_url = _extract_download_url(dl)
        if not dl_url:
            raise RuntimeError(f"Could not extract signed download URL from DownloadRecording response: {dl}")

        _http_download(dl_url, out_path)

        stem_paths: dict[str, str] = {}
        if save_stems and stem_type.upper() == "FULL":
            stems_dir = target_dir / "stems" / out_path.stem
            stems_dir.mkdir(parents=True, exist_ok=True)
            for st in ("DRUMS", "BASS", "INSTRUMENTS"):
                try:
                    sdl = self.call_tool(
                        "DownloadRecording",
                        {"id": recording_id, "options": {"fileType": file_type.upper(), "stemType": st}},
                    )
                    surl = _extract_download_url(sdl)
                    if surl:
                        sp = stems_dir / f"{st.lower()}.{ext}"
                        _http_download(surl, sp)
                        stem_paths[st.lower()] = str(sp.relative_to(STUDIO_ROOT))
                except Exception:
                    continue

        rel_studio = str(out_path.relative_to(STUDIO_ROOT))
        rel_bgm = f"{category}/{fname}"
        entry = {
            "filename": fname,
            "category": category,
            "bpm": bpm,
            "beat_interval_s": round(60.0 / max(1, bpm), 3),
            "mood": _camel_slug(mood, 16),
            "title": title,
            "artist": artist,
            "epidemic_id": recording_id,
            "source_site": "Epidemic_Sound",
            "duration_s": dur_s,
            "notes": notes or f"Epidemic Sound ({dur_s}s)",
            "saved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "path": rel_studio,
            "relpath": rel_bgm,
        }
        if stem_paths:
            entry["stems"] = stem_paths
        if stem_type.upper() == "FULL":
            _upsert_music_catalog(bgm_root / "music_catalog.json", entry)
        return entry

    def _lookup_recording_meta(self, recording_id: str) -> dict[str, Any]:
        rows = self.search_recordings(
            term=None,
            vocals=None,
            first=1,
            exclude_used=False,
        )
        # Try explicit recordingIDs filter
        raw = self.call_tool("SearchRecordings", {"filter": {"recordingIDs": [recording_id]}, "first": 1})
        nodes = _extract_recording_nodes(raw)
        return nodes[0] if nodes else (rows[0] if rows else {})


def _extract_recording_nodes(raw: Any) -> list[dict[str, Any]]:
    """Normalize Epidemic Sound GraphQL/MCP `RecordingSearchConnection` into clean flat dicts."""
    nodes_raw: list[Any] = []
    if isinstance(raw, dict):
        for key in ("recordings", "similarRecordings", "data", "result"):
            sub = raw.get(key)
            if isinstance(sub, dict) and isinstance(sub.get("nodes"), list):
                nodes_raw = sub["nodes"]
                break
            if isinstance(sub, dict) and isinstance(sub.get("recordings"), dict):
                nodes_raw = sub["recordings"].get("nodes") or []
                break
        if not nodes_raw and isinstance(raw.get("nodes"), list):
            nodes_raw = raw["nodes"]
    elif isinstance(raw, list):
        nodes_raw = raw

    cleaned: list[dict[str, Any]] = []
    for item in nodes_raw:
        if not isinstance(item, dict):
            continue
        rec = item.get("recording") if isinstance(item.get("recording"), dict) else item
        rid = rec.get("id")
        if not rid:
            continue
        af = rec.get("audioFile") or {}
        dur_ms = int(af.get("durationInMilliseconds") or 0)
        credits = rec.get("credits") or []
        artists = []
        for c in credits:
            if isinstance(c, dict) and isinstance(c.get("artist"), dict):
                aname = c["artist"].get("name")
                if aname and aname not in artists:
                    artists.append(aname)
        tags = rec.get("tags") or []
        moods: list[str] = []
        genres: list[str] = []
        all_tags: list[str] = []
        for tg in tags:
            if not isinstance(tg, dict):
                continue
            dname = str(tg.get("displayName") or "").strip()
            dim = str((tg.get("dimension") or {}).get("name") or "").lower()
            if not dname:
                continue
            all_tags.append(dname)
            if "mood" in dim:
                moods.append(dname)
            elif "genre" in dim:
                genres.append(dname)
        stems = [s.get("type") for s in (rec.get("stems") or []) if isinstance(s, dict) and s.get("type")]
        cleaned.append({
            "id": str(rid),
            "title": str(rec.get("title") or "Untitled"),
            "artist": artists[0] if artists else "Epidemic Sound",
            "bpm": int(rec.get("bpm") or 0),
            "duration_s": round(dur_ms / 1000.0, 2),
            "mood": moods[0] if moods else (genres[0] if genres else "Dynamic"),
            "moods": moods,
            "genres": genres,
            "tags": all_tags[:8],
            "stems": stems,
            "preview_url": af.get("lqmp3Url") or "",
        })
    return cleaned


def _extract_download_url(dl: Any) -> str | None:
    if isinstance(dl, str):
        m = re.search(r"https://[^\s\"']+", dl)
        return m.group(0) if m else None
    if isinstance(dl, dict):
        for k in ("url", "downloadUrl", "signedUrl", "assetUrl"):
            if isinstance(dl.get(k), str) and dl[k].startswith("http"):
                return dl[k]
        for v in dl.values():
            found = _extract_download_url(v)
            if found:
                return found
    return None


def _http_download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "AGVS-Studio/3.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    if len(data) < 10_000:
        raise RuntimeError(f"Downloaded audio payload too small ({len(data)} bytes) for {dest.name}")
    dest.write_bytes(data)


def _upsert_music_catalog(catalog_path: Path, entry: dict[str, Any]) -> None:
    data: dict[str, Any] = {"tracks": []}
    if catalog_path.exists():
        try:
            data = json.loads(catalog_path.read_text(encoding="utf-8"))
        except Exception:
            data = {"tracks": []}
    tracks = [t for t in (data.get("tracks") or []) if t.get("filename") != entry["filename"]]
    tracks.append(entry)
    data["tracks"] = tracks
    catalog_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_stdio_mcp_proxy() -> None:
    """
    Thin JSON-RPC 2.0 Stdio -> Streamable-HTTP proxy so Antigravity `mcp_config.json`
    can expose all native Epidemic Sound MCP tools cleanly with Bearer auth from 1Password/direnv.
    """
    client = EpidemicSoundMCPClient()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        req_id = msg.get("id")
        try:
            resp = client.raw_post(msg)
            if req_id is not None and resp is not None:
                sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
                sys.stdout.flush()
        except urllib.error.HTTPError as exc:
            if req_id is not None:
                err_body = exc.read().decode("utf-8", errors="replace")[:400]
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"HTTP {exc.code}: {err_body}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            if req_id is not None:
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()


def main() -> None:
    ap = argparse.ArgumentParser(description="AGVS Epidemic Sound MCP searcher, stem downloader & stdio bridge.")
    ap.add_argument("--mcp-stdio", action="store_true", help="Run as an MCP Stdio-to-HTTP proxy server.")
    ap.add_argument("--similar", type=str, default=None, help="Find tracks acoustically similar to an external song (e.g. 'AC/DC Dogs of War').")
    ap.add_argument("--search", type=str, default=None, help="Search Epidemic Sound catalog by keyword/vibe.")
    ap.add_argument("--topic", type=str, default=None, help="Search Epidemic Sound catalog by video topic.")
    ap.add_argument("--bpm-min", type=int, default=None)
    ap.add_argument("--bpm-max", type=int, default=None)
    ap.add_argument("--dur-min", type=int, default=90, help="Min duration in seconds.")
    ap.add_argument("--dur-max", type=int, default=300, help="Max duration in seconds.")
    ap.add_argument("--allow-vocals", action="store_true", help="Allow vocal tracks (default: instrumental only so VO never clashes).")
    ap.add_argument("--genres", type=str, default=None, help="Comma-separated genre slugs (e.g. rock,blues).")
    ap.add_argument("--moods", type=str, default=None, help="Comma-separated mood slugs (e.g. energetic,driving).")
    ap.add_argument("--instruments", type=str, default=None, help="Comma-separated instrument slugs (e.g. electric-guitar,drums).")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--exclude-project", type=str, default=None, help="Ignore current project when checking past-project reuse.")
    ap.add_argument("--download", type=str, default=None, help="Recording UUID to download into 01_Curated_BGM.")
    ap.add_argument("--category", type=str, default="03_Punchy_Climbs", choices=VALID_BGM_CATEGORIES)
    ap.add_argument("--format", type=str, default="MP3", choices=["MP3", "WAV"])
    ap.add_argument("--stems", action="store_true", help="Also download isolated DRUMS, BASS, and INSTRUMENTS stems.")
    ap.add_argument("--notes", type=str, default="")
    args = ap.parse_args()

    if args.mcp_stdio:
        run_stdio_mcp_proxy()
        return

    client = EpidemicSoundMCPClient()
    vocals_filter: bool | None = None if args.allow_vocals else False

    if args.download:
        entry = client.download_recording(
            args.download,
            category=args.category,
            file_type=args.format,
            save_stems=args.stems,
            notes=args.notes,
        )
        print(json.dumps(entry, indent=2, ensure_ascii=False))
        return

    if args.similar:
        ref, tracks = client.search_similar_to_external_song(
            args.similar,
            vocals=vocals_filter,
            bpm_min=args.bpm_min,
            bpm_max=args.bpm_max,
            dur_min_s=args.dur_min,
            dur_max_s=args.dur_max,
            first=args.limit,
            exclude_project=args.exclude_project,
        )
        print(json.dumps({"external_reference": ref, "matches": tracks}, indent=2, ensure_ascii=False))
        return

    tracks = client.search_recordings(
        term=args.search,
        topic=args.topic,
        bpm_min=args.bpm_min,
        bpm_max=args.bpm_max,
        dur_min_s=args.dur_min,
        dur_max_s=args.dur_max,
        vocals=vocals_filter,
        genres=[g.strip() for g in args.genres.split(",") if g.strip()] if args.genres else None,
        moods=[m.strip() for m in args.moods.split(",") if m.strip()] if args.moods else None,
        instruments=[i.strip() for i in args.instruments.split(",") if i.strip()] if args.instruments else None,
        first=args.limit,
        exclude_used=True,
        exclude_project=args.exclude_project,
    )
    print(json.dumps({"matches": tracks}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
