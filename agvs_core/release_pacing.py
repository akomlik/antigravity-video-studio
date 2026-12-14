"""
agvs_core/release_pacing.py
Active "Heat-of-Production" Release Air-Traffic Controller, Collision Guard & Drip Queue (`agvs-release-queue`).

Enforces spacing between `public` YouTube releases across multi-video editing sessions:
  (a) Same-Language Collision (< 36h) between `main_feature` releases (`EN` vs `EN`, `RU` vs `RU`)
  (b) Same-Project `Option B` Sibling Collision (< 12h) between counterpart `EN` and `RU` editions
  (c) Daily Cap Exceeded (> 1 `EN` or > 1 `RU` public flip within any 24h window)
  (d) Lab Leak (`release_tier == "lab_exercise"` requested as `public`)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

from agvs_core.config import get_project_catalog_root

LAB_EXERCISE_PLAYLIST_TITLE = "AGVS Filmmaking & Gear Lab"
SAME_LANGUAGE_MIN_SPACING_HOURS = 36.0
OPTION_B_SIBLING_MIN_SPACING_HOURS = 12.0
DAILY_CAP_WINDOW_HOURS = 24.0


class ReleaseCadenceChallengeError(RuntimeError):
    """Raised when a requested `public` upload or `unlisted -> public` flip violates AGVS release pacing rules."""

    def __init__(self, message: str, *, reasons: list[str] | None = None, recommended_offset: str = "+24h") -> None:
        super().__init__(message)
        self.reasons: list[str] = list(reasons or [])
        self.recommended_offset = recommended_offset


def _norm_lang(lang: str | None) -> str:
    clean = str(lang or "en").strip().lower()
    if clean == "uk":
        return "ua"
    return clean or "en"


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def format_utc_iso(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(value: str | dt.datetime) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc) if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    s = str(value or "").strip()
    if not s:
        raise ValueError("Empty UTC timestamp string")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(s)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_delay_or_iso_utc(spec: str, *, now_utc: dt.datetime | None = None) -> dt.datetime:
    """Parse `'+18h'`, `'+48h'`, `'+90m'`, `'+2d'`, or an explicit ISO-8601 UTC timestamp."""
    base = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    raw = str(spec or "").strip()
    m = re.fullmatch(r"\+?\s*(\d+(?:\.\d+)?)\s*([hmdHMD])", raw)
    if m:
        qty = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "h":
            return base + dt.timedelta(hours=qty)
        if unit == "m":
            return base + dt.timedelta(minutes=qty)
        if unit == "d":
            return base + dt.timedelta(days=qty)
    return parse_utc_iso(raw)


def extract_video_id(video_id_or_url: str | None) -> str | None:
    s = str(video_id_or_url or "").strip()
    if not s or "YOUR_VIDEO" in s.upper():
        return None
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    return None


def get_public_release_ledger_path(ledger_path: Path | None = None) -> Path:
    if ledger_path is not None:
        return Path(ledger_path).expanduser().resolve()
    env_override = os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER")
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".config" / "antigravity_studio" / "public_release_ledger.json").resolve()


def get_release_queue_path(queue_path: Path | None = None) -> Path:
    if queue_path is not None:
        return Path(queue_path).expanduser().resolve()
    env_override = os.environ.get("AGVS_RELEASE_QUEUE_FILE")
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".config" / "antigravity_studio" / "release_queue.json").resolve()


def load_public_release_ledger(ledger_path: Path | None = None) -> list[dict[str, Any]]:
    p = get_public_release_ledger_path(ledger_path)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        rows = raw.get("releases") if isinstance(raw, dict) else raw
        if isinstance(rows, list):
            return [dict(r) for r in rows if isinstance(r, dict) and r.get("video_id") and r.get("went_public_at_utc")]
    except Exception:
        pass
    return []


def save_public_release_ledger(entries: list[dict[str, Any]], ledger_path: Path | None = None) -> Path:
    p = get_public_release_ledger_path(ledger_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    dedup: dict[str, dict[str, Any]] = {}
    for row in entries:
        vid = str(row.get("video_id") or "").strip()
        ts = str(row.get("went_public_at_utc") or "").strip()
        if not vid or not ts:
            continue
        dedup[vid] = {
            "video_id": vid,
            "project_name": str(row.get("project_name") or ""),
            "lang": _norm_lang(row.get("lang")),
            "release_tier": (
                "lab_exercise"
                if str(row.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
                else "main_feature"
            ),
            "went_public_at_utc": format_utc_iso(parse_utc_iso(ts)),
        }
    ordered = sorted(dedup.values(), key=lambda x: x["went_public_at_utc"])
    payload = {
        "updated_at_utc": format_utc_iso(_utc_now()),
        "releases": ordered,
    }
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def record_public_release(
    *,
    video_id: str,
    project_name: str,
    lang: str = "en",
    release_tier: str = "main_feature",
    went_public_at_utc: str | dt.datetime | None = None,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    entries = load_public_release_ledger(ledger_path)
    ts_iso = format_utc_iso(parse_utc_iso(went_public_at_utc) if went_public_at_utc is not None else _utc_now())
    norm_tier = "lab_exercise" if str(release_tier or "").strip().lower() == "lab_exercise" else "main_feature"
    new_row = {
        "video_id": str(video_id).strip(),
        "project_name": str(project_name).strip(),
        "lang": _norm_lang(lang),
        "release_tier": norm_tier,
        "went_public_at_utc": ts_iso,
    }
    replaced = False
    for idx, row in enumerate(entries):
        if row.get("video_id") == new_row["video_id"]:
            entries[idx] = new_row
            replaced = True
            break
    if not replaced:
        entries.append(new_row)
    save_public_release_ledger(entries, ledger_path=ledger_path)
    return new_row


def hydrate_public_release_ledger(
    *,
    catalog_root: Path | None = None,
    youtube: Any | None = None,
    ledger_path: Path | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """
    Hydrate the public release ledger from existing `public_release_ledger.json`,
    `04_Project_Catalog/*/*/youtube_metadata.json` (`privacy_status == "public"`),
    and optional live YouTube channel uploads (`youtube` service).
    """
    by_vid: dict[str, dict[str, Any]] = {
        str(r["video_id"]): dict(r) for r in load_public_release_ledger(ledger_path)
    }

    cat_dir = Path(catalog_root).expanduser().resolve() if catalog_root is not None else get_project_catalog_root()
    if cat_dir.exists():
        for meta_p in sorted(cat_dir.glob("*/*/youtube_metadata.json")):
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except Exception:
                continue
            proj_name = str(meta.get("project_name") or meta_p.parent.name)
            tier = (
                "lab_exercise"
                if str(meta.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
                else "main_feature"
            )
            prim_lang = _norm_lang(meta.get("default_language") or meta.get("primary_language") or "en")
            priv = str(meta.get("privacy_status") or "unlisted").strip().lower()
            vid = extract_video_id(meta.get("published_video_id") or meta.get("published_youtube_url"))
            ts_hint = (
                meta.get("went_public_at_utc")
                or meta.get("published_at_utc")
                or meta.get("strava_crosslinked_at")
            )
            if not ts_hint:
                ts_hint = format_utc_iso(dt.datetime.fromtimestamp(meta_p.stat().st_mtime, tz=dt.timezone.utc))
            if vid and priv == "public" and vid not in by_vid:
                by_vid[vid] = {
                    "video_id": vid,
                    "project_name": proj_name,
                    "lang": prim_lang,
                    "release_tier": tier,
                    "went_public_at_utc": format_utc_iso(parse_utc_iso(ts_hint)),
                }
            ed_priv = str(meta.get("privacy_editions") or "").strip().lower()
            for ed_lang, ed_url in (meta.get("edition_urls") or {}).items():
                ed_vid = extract_video_id(ed_url)
                if ed_vid and ed_priv == "public" and ed_vid not in by_vid:
                    by_vid[ed_vid] = {
                        "video_id": ed_vid,
                        "project_name": proj_name,
                        "lang": _norm_lang(ed_lang),
                        "release_tier": tier,
                        "went_public_at_utc": format_utc_iso(parse_utc_iso(ts_hint)),
                    }

    if youtube is not None:
        try:
            ch_resp = youtube.channels().list(part="contentDetails", mine=True).execute()
            uploads_pl = (
                ((ch_resp.get("items") or [{}])[0].get("contentDetails") or {})
                .get("relatedPlaylists", {})
                .get("uploads")
            )
            if uploads_pl:
                pl_items = (
                    youtube.playlistItems()
                    .list(part="contentDetails", playlistId=uploads_pl, maxResults=25)
                    .execute()
                    .get("items", [])
                )
                vids = [
                    it.get("contentDetails", {}).get("videoId")
                    for it in pl_items
                    if it.get("contentDetails", {}).get("videoId")
                ]
                if vids:
                    v_resp = youtube.videos().list(part="snippet,status", id=",".join(vids)).execute()
                    for v_it in v_resp.get("items", []):
                        vid = str(v_it.get("id") or "")
                        status = v_it.get("status") or {}
                        snippet = v_it.get("snippet") or {}
                        if vid and status.get("privacyStatus") == "public" and vid not in by_vid:
                            pub_at = snippet.get("publishedAt")
                            if pub_at:
                                raw_lang = snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage") or "en"
                                by_vid[vid] = {
                                    "video_id": vid,
                                    "project_name": str(snippet.get("title") or vid)[:65],
                                    "lang": _norm_lang(str(raw_lang).split("-")[0]),
                                    "release_tier": "main_feature",
                                    "went_public_at_utc": format_utc_iso(parse_utc_iso(pub_at)),
                                }
        except Exception:
            pass

    merged = sorted(by_vid.values(), key=lambda x: x["went_public_at_utc"])
    if persist and (merged or get_public_release_ledger_path(ledger_path).exists()):
        save_public_release_ledger(merged, ledger_path=ledger_path)
    return merged


def check_public_release_cadence(
    *,
    project_name: str,
    lang: str = "en",
    release_tier: str = "main_feature",
    target_privacy: str = "unlisted",
    video_id: str | None = None,
    now_utc: dt.datetime | str | None = None,
    force_immediate_public: bool = False,
    ledger_entries: list[dict[str, Any]] | None = None,
    ledger_path: Path | None = None,
    simultaneous_option_b_public: bool = False,
) -> None:
    """
    Validate a requested `public` upload or `unlisted -> public` flip against the 4 AGVS cadence rules.
    Raises `ReleaseCadenceChallengeError` unless `force_immediate_public=True`.
    """
    if str(target_privacy or "unlisted").strip().lower() != "public":
        return
    if force_immediate_public:
        return

    eval_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    norm_lang = _norm_lang(lang)
    norm_tier = "lab_exercise" if str(release_tier or "main_feature").strip().lower() == "lab_exercise" else "main_feature"
    entries = ledger_entries if ledger_entries is not None else load_public_release_ledger(ledger_path)

    reasons: list[str] = []
    recommended_offset = "+24h"

    # (d) Lab Leak
    if norm_tier == "lab_exercise":
        reasons.append(
            f"[Lab Leak] Project '{project_name}' has release_tier='lab_exercise' and must remain 'unlisted' "
            f"(organized in public playlist '{LAB_EXERCISE_PLAYLIST_TITLE}') rather than going 'public'."
        )

    # Simultaneous Option B dual-public check
    if simultaneous_option_b_public:
        reasons.append(
            f"[Same-Project Option B Sibling Collision (< {OPTION_B_SIBLING_MIN_SPACING_HOURS:.0f}h)] "
            f"Both EN and RU editions of '{project_name}' were requested as 'public' simultaneously (0.0h gap). "
            "Upload RU as 'unlisted' first and stagger its 'public' flip +18h..+24h after EN."
        )
        recommended_offset = "+18h"

    lang_counts_24h: dict[str, int] = {}
    total_24h = 0

    for row in entries:
        r_vid = str(row.get("video_id") or "").strip()
        if video_id and r_vid and r_vid == str(video_id).strip():
            continue
        try:
            r_ts = parse_utc_iso(row["went_public_at_utc"])
        except Exception:
            continue
        gap_h = abs((eval_now - r_ts).total_seconds()) / 3600.0
        r_lang = _norm_lang(row.get("lang"))
        r_proj = str(row.get("project_name") or "")
        r_tier = "lab_exercise" if str(row.get("release_tier") or "main_feature").strip().lower() == "lab_exercise" else "main_feature"

        # (a) Same-Language Collision (< 36h) between main_feature releases
        if norm_tier == "main_feature" and r_tier == "main_feature" and r_lang == norm_lang and gap_h < SAME_LANGUAGE_MIN_SPACING_HOURS:
            reasons.append(
                f"[Same-Language Collision (< {SAME_LANGUAGE_MIN_SPACING_HOURS:.0f}h)] "
                f"Another {norm_lang.upper()} main_feature ('{r_proj}', video_id={r_vid or '?'}) went public "
                f"{gap_h:.1f}h ago at {format_utc_iso(r_ts)}."
            )
            recommended_offset = "+48h"

        # (b) Same-Project Option B Sibling Collision (< 12h)
        if r_proj and r_proj == project_name and r_lang != norm_lang and gap_h < OPTION_B_SIBLING_MIN_SPACING_HOURS:
            reasons.append(
                f"[Same-Project Option B Sibling Collision (< {OPTION_B_SIBLING_MIN_SPACING_HOURS:.0f}h)] "
                f"Counterpart {r_lang.upper()} edition (video_id={r_vid or '?'}) of '{project_name}' went public "
                f"{gap_h:.1f}h ago at {format_utc_iso(r_ts)} (minimum 12h stagger; +18h..+24h recommended)."
            )
            if recommended_offset != "+48h":
                recommended_offset = "+18h"

        if gap_h < DAILY_CAP_WINDOW_HOURS:
            lang_counts_24h[r_lang] = lang_counts_24h.get(r_lang, 0) + 1
            total_24h += 1

    # (c) Daily Cap Exceeded (> 1 EN and 1 RU public flip in the same 24h window)
    projected_en = lang_counts_24h.get("en", 0) + (1 if norm_lang == "en" else 0)
    projected_ru = lang_counts_24h.get("ru", 0) + (1 if norm_lang == "ru" else 0)
    projected_this = lang_counts_24h.get(norm_lang, 0) + 1
    if projected_en > 1 or projected_ru > 1 or projected_this > 1 or (total_24h + 1) > 2:
        reasons.append(
            f"[Daily Cap Exceeded] Flipping '{project_name}' ({norm_lang.upper()}) to public at {format_utc_iso(eval_now)} "
            f"would exceed the 24-hour cap of at most 1 EN and 1 RU public flip "
            f"(24h window already has: EN={lang_counts_24h.get('en', 0)}, RU={lang_counts_24h.get('ru', 0)}, total={total_24h})."
        )

    if reasons:
        joined = "\n  • ".join(reasons)
        msg = (
            f"AGVS Release Air-Traffic Control Challenge for '{project_name}' [{norm_lang.upper()}]:\n"
            f"  • {joined}\n"
            f"Recommended action: Keep this video `unlisted` right now (cross-links and pinned comments work immediately!) "
            f"and queue its `public` flip for `{recommended_offset}` via `agvs-release-queue` "
            "(or pass `--force-immediate-public` ONLY after explicit operator confirmation)."
        )
        raise ReleaseCadenceChallengeError(msg, reasons=reasons, recommended_offset=recommended_offset)


# ---------------------------------------------------------------------------
# Drip Queue (`~/.config/antigravity_studio/release_queue.json`)
# ---------------------------------------------------------------------------
def load_release_queue(queue_path: Path | None = None) -> list[dict[str, Any]]:
    p = get_release_queue_path(queue_path)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        items = raw.get("queue") if isinstance(raw, dict) else raw
        if isinstance(items, list):
            return [dict(it) for it in items if isinstance(it, dict) and it.get("video_id")]
    except Exception:
        pass
    return []


def save_release_queue(items: list[dict[str, Any]], queue_path: Path | None = None) -> Path:
    p = get_release_queue_path(queue_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at_utc": format_utc_iso(_utc_now()),
        "queue": items,
    }
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def _resolve_meta_context(
    *,
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    mp: Path | None = None
    if metadata_path is not None:
        mp = Path(metadata_path).expanduser().resolve()
    elif project_dir is not None:
        cand = Path(project_dir).expanduser().resolve()
        mp = cand if cand.is_file() else (cand / "youtube_metadata.json")
    if mp and mp.exists():
        try:
            return json.loads(mp.read_text(encoding="utf-8")), mp
        except Exception:
            return {}, mp
    return {}, mp


def enqueue_public_release(
    *,
    delay_or_iso: str,
    video_id: str | None = None,
    project_name: str | None = None,
    lang: str = "en",
    kind: str = "public_flip",
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
) -> dict[str, Any]:
    meta, mp = _resolve_meta_context(metadata_path=metadata_path, project_dir=project_dir)
    norm_lang = _norm_lang(lang)
    eff_proj = project_name or meta.get("project_name") or (mp.parent.name if mp else "unknown_project")
    eff_tier = (
        "lab_exercise"
        if str(meta.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
        else "main_feature"
    )
    if eff_tier == "lab_exercise":
        raise ReleaseCadenceChallengeError(
            f"[Lab Leak] Cannot queue 'public' flip for lab_exercise '{eff_proj}'; keep it 'unlisted' in '{LAB_EXERCISE_PLAYLIST_TITLE}'.",
            reasons=["[Lab Leak] release_tier='lab_exercise'"],
        )

    eff_vid = extract_video_id(video_id)
    if not eff_vid and meta:
        if kind == "option_b_ru" or norm_lang == "ru":
            eff_vid = extract_video_id((meta.get("edition_urls") or {}).get("ru"))
        if not eff_vid:
            eff_vid = extract_video_id(meta.get("published_video_id") or meta.get("published_youtube_url"))
    if not eff_vid:
        raise ValueError(
            "Could not resolve YouTube video_id to queue. Pass --video-id <ID> or --metadata <youtube_metadata.json> with published_video_id / edition_urls['ru']."
        )

    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    due_utc = parse_delay_or_iso_utc(delay_or_iso, now_utc=base_now)

    items = load_release_queue(queue_path)
    entry = {
        "video_id": eff_vid,
        "project_name": str(eff_proj),
        "lang": norm_lang,
        "release_tier": eff_tier,
        "kind": kind,
        "queued_at_utc": format_utc_iso(base_now),
        "publish_after_utc": format_utc_iso(due_utc),
        "metadata_path": str(mp) if mp else None,
        "status": "pending",
    }
    replaced = False
    for idx, it in enumerate(items):
        if it.get("video_id") == eff_vid and it.get("status") == "pending":
            items[idx] = entry
            replaced = True
            break
    if not replaced:
        items.append(entry)
    items.sort(key=lambda x: str(x.get("publish_after_utc") or ""))
    save_release_queue(items, queue_path=queue_path)
    return entry


def _default_flip_video_public(video_id: str) -> None:
    from agvs_core.youtube_pub import get_youtube_service

    yt = get_youtube_service()
    cur = yt.videos().list(part="status", id=video_id).execute().get("items", [])
    status_body = cur[0]["status"] if cur else {}
    status_body["privacyStatus"] = "public"
    yt.videos().update(part="status", body={"id": video_id, "status": status_body}).execute()


def run_due_release_queue(
    *,
    now_utc: dt.datetime | None = None,
    dry_run: bool = False,
    force_immediate_public: bool = False,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    flip_fn: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    eval_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    items = load_release_queue(queue_path)
    ledger = load_public_release_ledger(ledger_path)
    exec_flip = flip_fn or _default_flip_video_public

    flipped: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    pending_not_due: list[dict[str, Any]] = []

    for it in items:
        if it.get("status") != "pending":
            continue
        due_dt = parse_utc_iso(it["publish_after_utc"])
        if due_dt > eval_now:
            pending_not_due.append(it)
            continue
        try:
            check_public_release_cadence(
                project_name=str(it.get("project_name") or ""),
                lang=str(it.get("lang") or "en"),
                release_tier=str(it.get("release_tier") or "main_feature"),
                target_privacy="public",
                video_id=str(it["video_id"]),
                now_utc=eval_now,
                force_immediate_public=force_immediate_public,
                ledger_entries=ledger,
            )
        except ReleaseCadenceChallengeError as exc:
            it["last_challenge"] = str(exc)
            deferred.append({"video_id": it["video_id"], "project_name": it.get("project_name"), "reasons": exc.reasons})
            continue

        if not dry_run:
            exec_flip(str(it["video_id"]))
            it["status"] = "completed"
            it["completed_at_utc"] = format_utc_iso(eval_now)
            it.pop("last_challenge", None)
            rec = record_public_release(
                video_id=str(it["video_id"]),
                project_name=str(it.get("project_name") or ""),
                lang=str(it.get("lang") or "en"),
                release_tier=str(it.get("release_tier") or "main_feature"),
                went_public_at_utc=eval_now,
                ledger_path=ledger_path,
            )
            ledger.append(rec)
            mp_str = it.get("metadata_path")
            if mp_str and Path(mp_str).exists():
                try:
                    m_obj = json.loads(Path(mp_str).read_text(encoding="utf-8"))
                    if m_obj.get("published_video_id") == it["video_id"]:
                        m_obj["privacy_status"] = "public"
                        m_obj["went_public_at_utc"] = format_utc_iso(eval_now)
                    elif it.get("lang") == "ru":
                        m_obj["privacy_editions"] = "public"
                    Path(mp_str).write_text(json.dumps(m_obj, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
        flipped.append(dict(it))

    if not dry_run:
        save_release_queue(items, queue_path=queue_path)

    return {
        "evaluated_at_utc": format_utc_iso(eval_now),
        "dry_run": dry_run,
        "flipped": flipped,
        "deferred": deferred,
        "pending_not_due_count": len(pending_not_due),
    }


_LEADING_HYPHEN_VID_VALUE_FLAGS = frozenset(
    {"--update-video-id", "--reuse-en-id", "--delete-old-editions", "--video-id", "--register-url"}
)


def normalize_cli_leading_hyphen_video_ids(argv: list[str] | None) -> list[str]:
    """
    Prevent Python `argparse` from misinterpreting 11-char Base64url YouTube video IDs that begin
    with a hyphen (e.g. `-5YtlUmyhbg`) as unknown CLI option flags across single-arg flags and
    `--set-privacy <VIDEO_ID> <PRIVACY>`.
    """
    import sys as _sys

    raw = list(_sys.argv[1:] if argv is None else argv)
    out: list[str] = []
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok in _LEADING_HYPHEN_VID_VALUE_FLAGS and (i + 1) < len(raw):
            nxt = raw[i + 1]
            if nxt.startswith("-") and not nxt.startswith("--") and nxt != "-h":
                out.append(f"{tok}={nxt}")
                i += 2
                continue
        elif tok == "--set-privacy" and (i + 2) < len(raw):
            nxt = raw[i + 1]
            if nxt.startswith("-") and not nxt.startswith("--") and nxt != "-h":
                out.extend([tok, f"ytid:{nxt}", raw[i + 2]])
                i += 3
                continue
        out.append(tok)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agvs-release-queue",
        description="AGVS YouTube public release air-traffic controller & staggered drip queue",
    )
    ap.add_argument("action", nargs="?", choices=["status", "run"], help="Optional action: 'status' or 'run'")
    ap.add_argument("--queue-public", metavar="OFFSET_OR_UTC", help="Queue a video's unlisted -> public flip (e.g. '+48h', '+24h')")
    ap.add_argument("--queue-option-b-ru", metavar="OFFSET_OR_UTC", help="Queue an Option B Russian 4K edition public flip (e.g. '+18h')")
    ap.add_argument("--video-id", help="11-char YouTube video ID or URL")
    ap.add_argument("--metadata", help="Path to youtube_metadata.json")
    ap.add_argument("--project-dir", help="Path to 04_Project_Catalog/YEAR/<project>")
    ap.add_argument("--project-name", help="Project identifier override")
    ap.add_argument("--lang", default=None, help="Edition audio language ('en', 'ru', 'ua')")
    ap.add_argument("--dry-run", action="store_true", help="Preview due queue executions without calling YouTube API")
    ap.add_argument("--force-immediate-public", action="store_true", help="Explicitly override cadence spacing challenges during 'run'")
    ap.add_argument("--queue-file", help="Override path to release_queue.json")
    ap.add_argument("--ledger-file", help="Override path to public_release_ledger.json")
    args = ap.parse_args(normalize_cli_leading_hyphen_video_ids(argv))

    q_path = Path(args.queue_file).expanduser().resolve() if args.queue_file else None
    l_path = Path(args.ledger_file).expanduser().resolve() if args.ledger_file else None
    m_path = Path(args.metadata).expanduser().resolve() if args.metadata else None
    p_dir = Path(args.project_dir).expanduser().resolve() if args.project_dir else None

    if args.queue_public or args.queue_option_b_ru:
        is_opt_b_ru = bool(args.queue_option_b_ru)
        delay_spec = args.queue_option_b_ru if is_opt_b_ru else args.queue_public
        entry = enqueue_public_release(
            delay_or_iso=str(delay_spec),
            video_id=args.video_id,
            project_name=args.project_name,
            lang=args.lang or ("ru" if is_opt_b_ru else "en"),
            kind="option_b_ru" if is_opt_b_ru else "public_flip",
            metadata_path=m_path,
            project_dir=p_dir,
            queue_path=q_path,
        )
        print(json.dumps({"queued": entry}, indent=2, ensure_ascii=False))
        return 0

    action = args.action or "status"
    if action == "run":
        res = run_due_release_queue(
            dry_run=args.dry_run,
            force_immediate_public=args.force_immediate_public,
            queue_path=q_path,
            ledger_path=l_path,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    now = _utc_now()
    queue_items = load_release_queue(q_path)
    ledger_items = load_public_release_ledger(l_path)
    enriched: list[dict[str, Any]] = []
    for it in queue_items:
        row = dict(it)
        if row.get("publish_after_utc"):
            rem_h = (parse_utc_iso(row["publish_after_utc"]) - now).total_seconds() / 3600.0
            row["hours_until_due"] = round(rem_h, 2)
        enriched.append(row)
    print(
        json.dumps(
            {
                "now_utc": format_utc_iso(now),
                "queue_file": str(get_release_queue_path(q_path)),
                "ledger_file": str(get_public_release_ledger_path(l_path)),
                "recent_public_releases": ledger_items[-6:],
                "queue": enriched,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
