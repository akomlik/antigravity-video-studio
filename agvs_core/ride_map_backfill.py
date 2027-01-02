#!/usr/bin/env python3
"""
Backfill self-hosted AGVS Interactive GPS Map, Street View & Synced Video links
(`https://akomlik.github.io/antigravity-video-studio/ride-map/#<slug>`) across all
historical YouTube ride & hike videos (2017-2026) that have a matching GPS track.

Two-stage safe pipeline:
  1. `export-routes` (0 YouTube API quota):
     - Fetches/caches 1Hz Strava GPS + altitude streams (or local `.GPX` tracks).
     - Enforces `trim_gpx_for_public_privacy()` (off-center 420 m start/finish clip
       + permanent 620 m West San Jose home privacy exclusion).
     - Writes `docs/ride-map/routes/<YYYY-MM-DD_yt_VID>.json` ready for GitHub Pages.
  2. `update-youtube` (quota-guarded `videos.update`, 50 units/video):
     - Verifies the live GitHub Pages route JSON returns HTTP 200 before linking.
     - Prepends localized Line 1 (`🗺️ Interactive Map, Street View & Synced Video: <url>`)
       above 100% of the original historical description via `inject_ride_map_into_description()`.
     - Honors `--max-updates` to reserve daily YouTube Data API quota for active 4K uploads
       and saves resumable progress state.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import agvs_core.youtube_pub as yp
from agvs_core.config import get_home_privacy_geofences
from agvs_core.ride_map import (
    DEFAULT_AGVS_RIDE_MAP_BASE_URL,
    RIDE_MAP_ROUTES_DIR,
    build_ride_map_payload_from_points,
    inject_ride_map_into_description,
)
from agvs_core.strava_intel import strava_get
from agvs_core.telemetry_gpx import haversine_m, load_gpx_track

CYRILLIC_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]")
UKRAINIAN_CHARS_RE = re.compile(r"[ІіЇїЄєҐґ]")

# Multi-day compilation / overview titles that should not be pinned to a single day's Strava ride
COMPILATION_TITLE_RE = re.compile(
    r"\b(best\s+of\s+20\d{2}|20\d{2}\s+season\s+recap|year\s+in\s+review|all\s+20\d{2}\s+rides|"
    r"family\s+documentary|cycling\s+showcase)\b",
    re.I,
)


def detect_description_lang(snippet: dict[str, Any]) -> str:
    for field in ("defaultLanguage", "defaultAudioLanguage"):
        val = str(snippet.get(field) or "").strip().lower()
        if val.startswith("ru"):
            return "ru"
        if val.startswith(("uk", "ua")):
            return "uk"
        if val.startswith("en"):
            return "en"
    title = str(snippet.get("title") or "")
    if UKRAINIAN_CHARS_RE.search(title):
        return "uk"
    if CYRILLIC_RE.search(title):
        return "ru"
    return "en"


def load_points_for_match(
    match: dict[str, Any],
    streams_cache_dir: Path,
) -> tuple[list[dict[str, Any]], str]:
    """Return `(pts, source_kind)` from local `.GPX` or cached/live Strava 1Hz streams."""
    local_gpx = match.get("local_gpx")
    strava_info = match.get("strava")

    # Prefer local GPX only when there is no Strava match OR single-activity day matches same region
    if local_gpx and not strava_info:
        gp = Path(local_gpx["path"])
        if gp.exists():
            pts = load_gpx_track(gp)
            if len(pts) >= 20:
                return pts, "local_gpx"

    if strava_info and strava_info.get("id"):
        aid = int(strava_info["id"])
        streams_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_p = streams_cache_dir / f"{aid}.json"
        streams: dict[str, Any] | None = None
        if cache_p.exists():
            try:
                streams = json.loads(cache_p.read_text(encoding="utf-8"))
            except Exception:
                streams = None

        if streams is None:
            streams = strava_get(
                f"/activities/{aid}/streams",
                {"keys": "latlng,altitude,time,distance", "key_by_type": "true"},
            )
            if isinstance(streams, dict):
                cache_p.write_text(json.dumps(streams, separators=(",", ":")), encoding="utf-8")

        if isinstance(streams, dict):
            latlng = (streams.get("latlng") or {}).get("data") or []
            alt = (streams.get("altitude") or {}).get("data") or []
            t_arr = (streams.get("time") or {}).get("data") or []
            pts: list[dict[str, Any]] = []
            for idx, ll in enumerate(latlng):
                if not isinstance(ll, (list, tuple)) or len(ll) < 2:
                    continue
                if ll[0] is None or ll[1] is None:
                    continue
                ele_m = float(alt[idx]) if idx < len(alt) and alt[idx] is not None else 0.0
                pt: dict[str, Any] = {
                    "lat": float(ll[0]),
                    "lon": float(ll[1]),
                    "ele": ele_m,
                }
                if idx < len(t_arr) and t_arr[idx] is not None:
                    pt["t_rel_s"] = float(t_arr[idx])
                pts.append(pt)
            if len(pts) >= 20:
                return pts, "strava_streams"

    # Fallback to local GPX if Strava stream was unavailable
    if local_gpx:
        gp = Path(local_gpx["path"])
        if gp.exists():
            pts = load_gpx_track(gp)
            if len(pts) >= 20:
                return pts, "local_gpx_fallback"

    return [], "none"


def assert_payload_home_privacy_clean(
    payload: dict[str, Any],
    slug: str,
    *,
    geofences: list[tuple[float, float, float]] | None = None,
) -> None:
    """Hard assertion that zero delta-decoded points fall inside permanent home exclusion zones."""
    fences = get_home_privacy_geofences() if geofences is None else list(geofences)
    if not fences:
        return
    la, lo = 0, 0
    for d in payload.get("d") or []:
        la += int(d[0])
        lo += int(d[1])
        lat_f = la / 100_000.0
        lon_f = lo / 100_000.0
        for h_lat, h_lon, h_rad in fences:
            dist = haversine_m(lat_f, lon_f, h_lat, h_lon)
            if dist < h_rad - 1.0:
                raise AssertionError(f"Privacy violation in {slug}: point ({lat_f}, {lon_f}) is {dist:.1f}m from home zone!")


def verify_live_route_http_200(slug: str, timeout_s: float = 10.0) -> bool:
    url = f"{DEFAULT_AGVS_RIDE_MAP_BASE_URL.rstrip('/')}/routes/{slug}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "AGVS-RideMapVerifier/1.0", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def cmd_export_routes(args: argparse.Namespace) -> int:
    matches_data = json.loads(Path(args.matches_json).read_text(encoding="utf-8"))
    yt_list = json.loads(Path(args.yt_cache_json).read_text(encoding="utf-8"))
    yt_by_id = {v["id"]: v for v in yt_list if isinstance(v, dict) and v.get("id")}

    exact_matches: list[dict[str, Any]] = matches_data.get("exact_matches") or []
    streams_cache_dir = Path(args.streams_cache_dir)
    routes_dir = Path(args.routes_dir)
    routes_dir.mkdir(parents=True, exist_ok=True)

    manifest_entries: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for idx, m in enumerate(exact_matches, 1):
        vid = m["vid"]
        ttl = m.get("title") or ""
        if COMPILATION_TITLE_RE.search(ttl):
            skipped.append({"vid": vid, "title": ttl, "reason": "compilation_title"})
            continue

        v_obj = yt_by_id.get(vid) or {}
        sn = v_obj.get("snippet") or {}
        desc = str(sn.get("description") or "")
        st = m.get("strava") or {}
        gpx = m.get("local_gpx") or {}
        ride_date = str(st.get("date") or gpx.get("date") or m.get("published") or "2026-01-01")[:10]
        slug = f"{ride_date}_yt_{vid}"
        out_path = routes_dir / f"{slug}.json"

        try:
            pts, src_kind = load_points_for_match(m, streams_cache_dir)
        except RuntimeError as exc:
            if "HTTP 429" in str(exc):
                print(f"[RATE LIMIT 429] Paused at {idx}/{len(exact_matches)} ({vid}). Re-run after 15-min Strava window resets!", flush=True)
                break
            print(f"  [skip] {vid} ({ttl[:45]}): stream fetch error: {exc}", flush=True)
            skipped.append({"vid": vid, "title": ttl, "reason": str(exc)})
            continue

        if len(pts) < 20:
            skipped.append({"vid": vid, "title": ttl, "reason": f"insufficient_points ({len(pts)})"})
            continue

        dist_mi = float(st["distance_mi"]) if st.get("distance_mi") else None
        elev_ft = float(st["elevation_ft"]) if st.get("elevation_ft") else None
        payload = build_ride_map_payload_from_points(
            pts,
            title=ttl,
            distance_mi=dist_mi,
            elevation_ft=elev_ft,
            tolerance_m=10.0,
            yt_id=vid,
            duration_s=float(m.get("duration_s") or 0.0),
            description_for_chapters=desc,
        )
        if not payload:
            skipped.append({"vid": vid, "title": ttl, "reason": "privacy_trim_too_short"})
            continue

        assert_payload_home_privacy_clean(payload, slug)
        out_path.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        map_url = f"{DEFAULT_AGVS_RIDE_MAP_BASE_URL.rstrip('/')}/#{slug}"
        manifest_entries.append(
            {
                "vid": vid,
                "slug": slug,
                "map_url": map_url,
                "ride_date": ride_date,
                "published": m.get("published", ""),
                "privacy": m.get("privacy", "unknown"),
                "views": int(m.get("views") or 0),
                "title": ttl,
                "match_basis": m.get("match_basis", ""),
                "gps_source": src_kind,
                "points_simplified": len(payload.get("d") or []),
                "chapters_count": len(payload.get("c") or []),
                "strava_id": st.get("id"),
            }
        )
        if idx % 15 == 0 or idx == len(exact_matches):
            print(f"  Exported {len(manifest_entries)} routes so far ({idx}/{len(exact_matches)} processed)...", flush=True)

    out_manifest = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "exported_count": len(manifest_entries),
        "skipped_count": len(skipped),
        "entries": manifest_entries,
        "skipped": skipped,
    }
    Path(args.manifest_out).write_text(json.dumps(out_manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDONE export-routes: {len(manifest_entries)} route JSONs written, {len(skipped)} skipped.", flush=True)
    return 0


def cmd_update_youtube(args: argparse.Namespace) -> int:
    manifest = json.loads(Path(args.manifest_out).read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = list(manifest.get("entries") or [])

    state_path = Path(args.state_json)
    state: dict[str, Any] = {"updated_vids": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {"updated_vids": {}}
    updated_vids: dict[str, Any] = state.setdefault("updated_vids", {})

    # Priority order: public before unlisted (skip private unless --include-private), newest year first, highest views first
    def _sort_key(e: dict[str, Any]) -> tuple[int, str, int]:
        priv_rank = 2 if e.get("privacy") == "public" else (1 if e.get("privacy") == "unlisted" else 0)
        pub_year = str(e.get("published") or e.get("ride_date") or "")[:4]
        return (priv_rank, pub_year, int(e.get("views") or 0))

    pending = [
        e for e in sorted(entries, key=_sort_key, reverse=True)
        if e["vid"] not in updated_vids
        and (args.include_private or e.get("privacy") in ("public", "unlisted"))
    ]

    print(f"Total exported routes: {len(entries)} | Already updated: {len(updated_vids)} | Pending eligible: {len(pending)}", flush=True)
    if not pending:
        return 0

    batch = pending[: int(args.max_updates)]
    print(f"Processing batch of up to {len(batch)} videos (max_updates={args.max_updates}, dry_run={args.dry_run})...", flush=True)

    # Verify first & sample live HTTP 200 on GitHub Pages unless --skip-http-check or --dry-run
    if not args.dry_run and not args.skip_http_check:
        probe_slug = batch[0]["slug"]
        ok = False
        for wait_try in range(8):
            if verify_live_route_http_200(probe_slug):
                ok = True
                break
            print(f"  Waiting for GitHub Pages deployment of {probe_slug}.json (attempt {wait_try + 1}/8)...", flush=True)
            time.sleep(10)
        if not ok:
            raise RuntimeError(f"GitHub Pages has not deployed {probe_slug}.json yet! Aborting YouTube description update to prevent 404 links.")
        print(f"  Verified live GitHub Pages HTTP 200 for {probe_slug}.json!", flush=True)

    yt = yp.get_youtube_service()

    # Fetch fresh snippet + localizations in 50-ID chunks (costs only 1 quota unit per 50 videos!)
    fresh_by_id: dict[str, dict[str, Any]] = {}
    for i in range(0, len(batch), 50):
        ids_chunk = [e["vid"] for e in batch[i : i + 50]]
        res = yt.videos().list(part="snippet,localizations,status", id=",".join(ids_chunk)).execute()
        for it in res.get("items") or []:
            fresh_by_id[it["id"]] = it

    done_this_run = 0
    for e in batch:
        vid = e["vid"]
        slug = e["slug"]
        map_url = e["map_url"]
        item = fresh_by_id.get(vid)
        if not item:
            print(f"  [skip] {vid}: not returned by videos.list", flush=True)
            continue

        if not args.dry_run and not args.skip_http_check and not verify_live_route_http_200(slug):
            print(f"  [skip] {vid}: {slug}.json not HTTP 200 yet", flush=True)
            continue

        sn = item["snippet"]
        old_desc = str(sn.get("description") or "")
        lang = detect_description_lang(sn)
        new_desc = inject_ride_map_into_description(old_desc, map_url, lang=lang)

        locs = item.get("localizations")
        locs_changed = False
        if isinstance(locs, dict) and locs:
            for lk, lv in locs.items():
                if isinstance(lv, dict) and lv.get("description"):
                    nd = inject_ride_map_into_description(str(lv["description"]), map_url, lang=lk)
                    if nd != lv["description"]:
                        lv["description"] = nd
                        locs_changed = True

        if new_desc == old_desc and not locs_changed:
            updated_vids[vid] = {"slug": slug, "status": "already_up_to_date", "ts": dt.datetime.now(dt.timezone.utc).isoformat()}
            continue

        if args.dry_run:
            line1 = new_desc.splitlines()[0] if new_desc else ""
            line2 = new_desc.splitlines()[1][:75] if len(new_desc.splitlines()) > 1 else "(empty)"
            print(f"  [DRY-RUN] {vid} ({e.get('published', '')[:10]} | {lang}) {sn.get('title', '')[:45]}\n    L1: {line1}\n    L2: {line2}", flush=True)
            done_this_run += 1
            continue

        sn_payload: dict[str, Any] = {
            "title": sn["title"],
            "description": new_desc,
            "categoryId": sn.get("categoryId", "19"),
        }
        if "tags" in sn:
            sn_payload["tags"] = sn["tags"]
        if sn.get("defaultLanguage") not in (None, "", "zxx", "und"):
            sn_payload["defaultLanguage"] = sn["defaultLanguage"]
        if sn.get("defaultAudioLanguage") not in (None, "", "zxx", "und"):
            sn_payload["defaultAudioLanguage"] = sn["defaultAudioLanguage"]

        upd_parts = ["snippet"]
        upd_body: dict[str, Any] = {"id": vid, "snippet": sn_payload}
        if locs_changed and isinstance(locs, dict):
            upd_parts.append("localizations")
            upd_body["localizations"] = locs

        try:
            yt.videos().update(part=",".join(upd_parts), body=upd_body).execute()
        except Exception as exc:
            err_s = str(exc)
            if "quotaExceeded" in err_s or "403" in err_s:
                print(f"\n[QUOTA GUARD] Stopped cleanly on {vid} after {done_this_run} updates: {err_s}", flush=True)
                break
            print(f"  [ERROR] {vid}: {err_s}", flush=True)
            continue

        done_this_run += 1
        updated_vids[vid] = {
            "slug": slug,
            "lang": lang,
            "updated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"  [{done_this_run}/{len(batch)}] Updated {vid} ({e.get('published', '')[:10]} | {e.get('privacy')} | {lang}): {sn['title'][:52]}", flush=True)

    if not args.dry_run:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    remaining = len(pending) - done_this_run
    print(f"\nSUMMARY update-youtube: updated={done_this_run}, remaining_pending={max(0, remaining)}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("export-routes", "update-youtube"), required=True)
    ap.add_argument("--matches-json", required=False, default="")
    ap.add_argument("--yt-cache-json", required=False, default="")
    ap.add_argument("--streams-cache-dir", default=str(Path.home() / ".cache" / "agvs" / "strava_streams"))
    ap.add_argument("--routes-dir", default=str(RIDE_MAP_ROUTES_DIR))
    ap.add_argument("--manifest-out", required=True)
    ap.add_argument(
        "--state-json",
        default=str(Path.home() / ".cache" / "agvs" / "historical_ride_map_backfill_state.json"),
    )
    ap.add_argument("--max-updates", type=int, default=65)
    ap.add_argument("--include-private", action="store_true")
    ap.add_argument("--skip-http-check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.mode == "export-routes":
        return cmd_export_routes(args)
    return cmd_update_youtube(args)


if __name__ == "__main__":
    raise SystemExit(main())
