#!/usr/bin/env python3
"""
agvs_core/token_profiler.py

Zero-Token Local Antigravity Token & KV-Cache Profiler (`agvs-token-profiler`).

Reads Antigravity's local read-only SQLite databases (`~/.gemini/antigravity/conversations/*.db`
and `conversation_summaries.db`) to decode exact server-reported protobuf token telemetry:
  - Uncached input tokens (`uncached_in`) vs. KV-cached input tokens (`cached_in`)
  - Visible output tokens (`out_vis`) + reasoning/thinking tokens (`out_think`)
  - Model identifier (`Gemini 4 Carbon (High)`, `Orchestrator`, etc.)
  - `> 5-minute` KV-cache eviction cliffs (`uncached_in >= 50,000` after `>= 290s` idle gap)
  - Per-step context growth spikes (`read_file` on `.py`/`.log`/`.jpg`, `schedule` timer polls)
  - Live real-time terminal HUD (`--watch`) with proactive 4m15s KV-cache expiry warnings.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Iterator, Optional
from zoneinfo import ZoneInfo

DEFAULT_AGY_DIR = Path.home() / ".gemini" / "antigravity"
KV_CACHE_TTL_WARN_S = 250  # Warn at 4m10s before ~5m00s server KV-cache expiry
KV_CACHE_CLIFF_TOKENS = 50_000


def _decode_varint(buf: bytes, pos: int, n: int) -> tuple[int, int]:
    res = 0
    shift = 0
    while pos < n:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    return res, pos


def iter_protobuf_fields(buf: bytes) -> Iterator[tuple[int, int, Any]]:
    """Minimal zero-dependency protobuf wire-format reader (`varint`, `64-bit`, `length-delimited`, `32-bit`)."""
    i = 0
    n = len(buf)
    while i < n:
        tag, i = _decode_varint(buf, i, n)
        fn, wt = tag >> 3, tag & 7
        if fn == 0:
            break
        if wt == 0:
            v, i = _decode_varint(buf, i, n)
            yield fn, wt, v
        elif wt == 1:
            if i + 8 > n:
                break
            yield fn, wt, buf[i : i + 8]
            i += 8
        elif wt == 2:
            ln, i = _decode_varint(buf, i, n)
            if ln < 0 or i + ln > n:
                break
            yield fn, wt, buf[i : i + ln]
            i += ln
        elif wt == 5:
            if i + 4 > n:
                break
            yield fn, wt, buf[i : i + 4]
            i += 4
        else:
            break


def weighted_quota_millions(uncached_in: int, cached_in: int, out_tot: int) -> float:
    """
    API-equivalent weighted token cost in Millions:
      1.0 * uncached_input + 0.10 * cached_input + 6.0 * (visible_output + thinking_output)
    """
    return (float(uncached_in) + 0.10 * float(cached_in) + 6.0 * float(out_tot)) / 1e6


def is_gemini_model(model_name: str) -> bool:
    low = (model_name or "").lower()
    if any(k in low for k in ("claude", "sonnet", "opus", "gpt", "o1", "o3")):
        return False
    return True


def load_conversation_titles_and_parents(agy_dir: Path = DEFAULT_AGY_DIR) -> tuple[dict[str, str], dict[str, str]]:
    titles: dict[str, str] = {}
    parents: dict[str, str] = {}
    sum_db = agy_dir / "conversation_summaries.db"
    if not sum_db.exists():
        return titles, parents
    try:
        with sqlite3.connect(f"file:{sum_db}?mode=ro", uri=True) as conn:
            for cid, title in conn.execute("SELECT conversation_id, title FROM conversation_summaries"):
                if cid and title:
                    titles[str(cid)] = str(title)
            for cid, pid in conn.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                if cid and pid:
                    parents[str(cid)] = str(pid)
    except Exception:
        pass
    return titles, parents


def parse_conversation_db(db_path: Path, min_epoch: int = 0) -> dict[str, Any]:
    """Extracts per-step server token telemetry and tool-call metadata from a single `<conversation_id>.db`."""
    cid = db_path.stem
    gen_models: dict[int, str] = {}
    llm_steps: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    user_turns = 0

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        for gidx, gblob in conn.execute("SELECT idx, data FROM gen_metadata"):
            if not gblob:
                continue
            m_disp = ""
            m_id = ""
            for fn, wt, val in iter_protobuf_fields(gblob):
                if fn == 1 and wt == 2:
                    for sfn, swt, sval in iter_protobuf_fields(val):
                        if sfn == 21 and swt == 2:
                            m_disp = sval.decode("utf-8", errors="replace")
                        elif sfn == 19 and swt == 2:
                            m_id = sval.decode("utf-8", errors="replace")
            gen_models[int(gidx)] = m_disp or m_id or "unknown"

        pending_tools: list[str] = []
        prev_ts: Optional[int] = None
        prev_ctx = 0

        for sidx, stype, mblob in conn.execute("SELECT idx, step_type, metadata FROM steps ORDER BY idx"):
            if int(stype) == 14:
                user_turns += 1
            if not mblob:
                continue
            ts_ep = 0
            u_in = c_in = o_tot = o_vis = o_thk = 0
            gidx_ref: Optional[int] = None
            tname = ""
            targs = ""

            for fn, wt, val in iter_protobuf_fields(mblob):
                if fn == 1 and wt == 2:
                    for sfn, swt, sval in iter_protobuf_fields(val):
                        if sfn == 1 and swt == 0:
                            ts_ep = int(sval)
                elif fn == 4 and wt == 2:
                    for sfn, swt, sval in iter_protobuf_fields(val):
                        if sfn == 2 and swt == 2:
                            tname = sval.decode("utf-8", errors="replace")
                        elif sfn == 3 and swt == 2:
                            targs = sval.decode("utf-8", errors="replace")
                elif fn == 9 and wt == 2:
                    for sfn, swt, sval in iter_protobuf_fields(val):
                        if swt == 0:
                            if sfn == 2:
                                u_in = int(sval)
                            elif sfn == 3:
                                o_tot = int(sval)
                            elif sfn == 5:
                                c_in = int(sval)
                            elif sfn == 9:
                                o_vis = int(sval)
                            elif sfn == 10:
                                o_thk = int(sval)
                elif fn == 20 and wt == 2:
                    for sfn, swt, sval in iter_protobuf_fields(val):
                        if sfn == 3 and swt == 0:
                            gidx_ref = int(sval)

            if tname:
                short_arg = ""
                try:
                    parsed = json.loads(targs)
                    if isinstance(parsed, dict):
                        short_arg = str(
                            parsed.get("Path")
                            or parsed.get("CommandLine")
                            or parsed.get("focus")
                            or parsed.get("ToolName")
                            or ""
                        )[:80].replace("\n", " ")
                except Exception:
                    short_arg = targs[:60].replace("\n", " ")
                label = f"{tname}({short_arg})" if short_arg else tname
                pending_tools.append(label)
                if ts_ep >= min_epoch:
                    tool_calls.append({"step": int(sidx), "ts": ts_ep, "name": tname, "arg": short_arg})

            if u_in or c_in or o_tot:
                ctx_tot = u_in + c_in
                idle_gap_s = (ts_ep - prev_ts) if (prev_ts and ts_ep and ts_ep >= prev_ts) else 0
                ctx_delta = ctx_tot - prev_ctx if prev_ctx > 0 else ctx_tot
                model_name = gen_models.get(gidx_ref or -1, "unknown")
                if ts_ep >= min_epoch:
                    llm_steps.append(
                        {
                            "step": int(sidx),
                            "ts": ts_ep,
                            "model": model_name,
                            "uncached_in": u_in,
                            "cached_in": c_in,
                            "ctx_total": ctx_tot,
                            "ctx_delta": ctx_delta,
                            "out_total": o_tot,
                            "out_visible": o_vis,
                            "out_thinking": o_thk,
                            "idle_gap_s": idle_gap_s,
                            "prev_tools": list(pending_tools[-4:]),
                        }
                    )
                prev_ts = ts_ep or prev_ts
                prev_ctx = ctx_tot
                pending_tools.clear()

    return {
        "conversation_id": cid,
        "user_turns": user_turns,
        "llm_steps": llm_steps,
        "tool_calls": tool_calls,
    }


def _detect_leak_warnings(tool_calls: list[dict[str, Any]], llm_steps: list[dict[str, Any]]) -> list[str]:
    flags: list[str] = []
    cliffs = [s for s in llm_steps if s["uncached_in"] >= KV_CACHE_CLIFF_TOKENS and s["idle_gap_s"] >= 285]
    if len(cliffs) >= 3:
        lost_m = sum(s["uncached_in"] for s in cliffs) / 1e6
        flags.append(f"{len(cliffs)}x >5m KV-busts ({lost_m:.1f}M uncached)")

    sched_polls = sum(1 for t in tool_calls if t["name"] in ("schedule", "manage_task"))
    if sched_polls >= 12:
        flags.append(f"{sched_polls} timer/task polls")

    py_reads = sum(1 for t in tool_calls if t["name"] == "read_file" and t["arg"].endswith(".py"))
    if py_reads >= 20:
        flags.append(f"{py_reads} .py reads")

    img_reads = sum(
        1 for t in tool_calls if t["name"] == "read_file" and Path(t["arg"]).suffix.lower() in {".jpg", ".jpeg", ".png"}
    )
    if img_reads >= 20:
        flags.append(f"{img_reads} imgs in main ctx")

    max_ctx = max((s["ctx_total"] for s in llm_steps), default=0)
    if max_ctx >= 350_000:
        flags.append(f"peak {max_ctx // 1000}k ctx")
    return flags


def run_summary_report(days: int = 7, agy_dir: Path = DEFAULT_AGY_DIR, tz_name: str = "America/Los_Angeles") -> int:
    tz = ZoneInfo(tz_name)
    now_dt = dt.datetime.now(tz)
    start_day = (now_dt - dt.timedelta(days=max(1, days) - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff_ep = int(start_day.timestamp())

    titles, parents = load_conversation_titles_and_parents(agy_dir)
    conv_dir = agy_dir / "conversations"
    if not conv_dir.exists():
        print(f"No Antigravity conversation DBs found at {conv_dir}", file=sys.stderr)
        return 1

    by_day: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {
            "convs": set(),
            "calls": 0,
            "u_in": 0,
            "c_in": 0,
            "out": 0,
            "think": 0,
            "busts": 0,
            "gemini_eff": 0.0,
            "other_eff": 0.0,
        }
    )
    by_root_conv: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {
            "calls": 0,
            "u_in": 0,
            "c_in": 0,
            "out": 0,
            "think": 0,
            "busts": 0,
            "max_ctx": 0,
            "subagents": set(),
            "models": collections.Counter(),
            "tools": [],
            "steps": [],
        }
    )

    for db_p in sorted(conv_dir.glob("*.db")):
        if db_p.stat().st_mtime < cutoff_ep:
            continue
        try:
            parsed = parse_conversation_db(db_p, min_epoch=cutoff_ep)
        except Exception:
            continue
        cid = parsed["conversation_id"]
        root_cid = parents.get(cid, cid)
        while root_cid in parents:
            root_cid = parents[root_cid]

        if not parsed["llm_steps"]:
            continue

        rc = by_root_conv[root_cid]
        if cid != root_cid:
            rc["subagents"].add(cid)
        rc["tools"].extend(parsed["tool_calls"])
        rc["steps"].extend(parsed["llm_steps"])

        for s in parsed["llm_steps"]:
            day = dt.datetime.fromtimestamp(s["ts"], tz=tz).strftime("%Y-%m-%d")
            eff = weighted_quota_millions(s["uncached_in"], s["cached_in"], s["out_total"])
            is_gem = is_gemini_model(s["model"])

            d = by_day[day]
            d["convs"].add(root_cid)
            d["calls"] += 1
            d["u_in"] += s["uncached_in"]
            d["c_in"] += s["cached_in"]
            d["out"] += s["out_total"]
            d["think"] += s["out_thinking"]
            if s["uncached_in"] >= KV_CACHE_CLIFF_TOKENS:
                d["busts"] += 1
            if is_gem:
                d["gemini_eff"] += eff
            else:
                d["other_eff"] += eff

            rc["calls"] += 1
            rc["u_in"] += s["uncached_in"]
            rc["c_in"] += s["cached_in"]
            rc["out"] += s["out_total"]
            rc["think"] += s["out_thinking"]
            rc["max_ctx"] = max(rc["max_ctx"], s["ctx_total"])
            if s["uncached_in"] >= KV_CACHE_CLIFF_TOKENS:
                rc["busts"] += 1
            rc["models"][s["model"]] += 1

    print(f"=== AGVS ANTIGRAVITY SERVER-TOKEN & KV-CACHE PROFILER (Last {days} Days · {tz_name}) ===")
    print(
        f"{'Date':<10} | {'Chats':>5} | {'Calls':>6} | {'Uncached In':>11} | {'Cached In':>11} | "
        f"{'Hit%':>6} | {'Busts':>5} | {'Out+Think':>9} | {'Gemini Eq*':>10} | {'Claude/3P':>9}"
    )
    print("-" * 108)
    tot_gem_eq = 0.0
    for day in sorted(by_day.keys()):
        r = by_day[day]
        tot_in = r["u_in"] + r["c_in"]
        hit = (100.0 * r["c_in"] / tot_in) if tot_in else 0.0
        tot_gem_eq += r["gemini_eff"]
        print(
            f"{day:<10} | {len(r['convs']):5d} | {r['calls']:6d} | {r['u_in']/1e6:9.2f} M | {r['c_in']/1e6:9.2f} M | "
            f"{hit:5.1f}% | {r['busts']:5d} | {r['out']/1e6:7.2f} M | {r['gemini_eff']:8.2f} M | {r['other_eff']:7.2f} M"
        )
    print("-" * 108)
    print(f"Rolling {days}-Day Weighted Gemini Quota Equivalent*: {tot_gem_eq:.2f} M  (*1.0x uncached + 0.1x cached + 6.0x output)\n")

    print("=== TOP CONVERSATIONS (SUBAGENTS ROLLED UP TO PARENT) & LEAK DIAGNOSTICS ===")
    ranked = []
    for rcid, r in by_root_conv.items():
        eff = weighted_quota_millions(r["u_in"], r["c_in"], r["out"])
        ranked.append((eff, rcid, r))
    ranked.sort(reverse=True)

    for eff, rcid, r in ranked[:15]:
        tot_in = r["u_in"] + r["c_in"]
        hit = (100.0 * r["c_in"] / tot_in) if tot_in else 0.0
        title = titles.get(rcid, "(untitled)")[:38]
        sub_tag = f" (+{len(r['subagents'])} sub)" if r["subagents"] else ""
        flags = _detect_leak_warnings(r["tools"], r["steps"])
        flag_str = " | ⚠️ " + ", ".join(flags) if flags else ""
        print(
            f"  {eff:6.2f}M eq | calls={r['calls']:4d} | uncached={r['u_in']/1e6:5.2f}M | "
            f"cached={r['c_in']/1e6:6.1f}M ({hit:4.1f}%) | {rcid[:8]} {title}{sub_tag}{flag_str}"
        )
    return 0


def run_inspect_chat(query: str, agy_dir: Path = DEFAULT_AGY_DIR, tz_name: str = "America/Los_Angeles") -> int:
    tz = ZoneInfo(tz_name)
    titles, _ = load_conversation_titles_and_parents(agy_dir)
    conv_dir = agy_dir / "conversations"
    q_low = query.strip().lower()

    target_db: Optional[Path] = None
    for db_p in sorted(conv_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True):
        cid = db_p.stem
        t = titles.get(cid, "")
        if cid.lower().startswith(q_low) or (q_low and q_low in t.lower()):
            target_db = db_p
            break
    if target_db is None:
        print(f"No conversation matching '{query}' found.", file=sys.stderr)
        return 1

    parsed = parse_conversation_db(target_db, min_epoch=0)
    cid = parsed["conversation_id"]
    steps = parsed["llm_steps"]
    tools = parsed["tool_calls"]
    title = titles.get(cid, "(untitled)")

    u_sum = sum(s["uncached_in"] for s in steps)
    c_sum = sum(s["cached_in"] for s in steps)
    o_sum = sum(s["out_total"] for s in steps)
    hit = (100.0 * c_sum / (u_sum + c_sum)) if (u_sum + c_sum) else 0.0
    print(f"=== DEEP FORENSIC PROFILE: {title} ({cid}) ===")
    print(
        f"User Turns: {parsed['user_turns']} | LLM Steps: {len(steps)} | Max Context: {max((s['ctx_total'] for s in steps), default=0):,} tok\n"
        f"Uncached In: {u_sum/1e6:.2f} M | Cached In: {c_sum/1e6:.2f} M ({hit:.1f}% hit) | Output: {o_sum/1e6:.2f} M | "
        f"Weighted Eq: {weighted_quota_millions(u_sum, c_sum, o_sum):.2f} M\n"
    )

    cliffs = [s for s in steps if s["uncached_in"] >= KV_CACHE_CLIFF_TOKENS]
    cliffs.sort(key=lambda s: s["uncached_in"], reverse=True)
    print(f"--- Top KV-Cache Busts (>= 50k uncached input tokens: {len(cliffs)} total) ---")
    for s in cliffs[:10]:
        ts_s = dt.datetime.fromtimestamp(s["ts"], tz=tz).strftime("%m-%d %H:%M:%S")
        gap_m = s["idle_gap_s"] / 60.0
        reason = f"idle {gap_m:.1f}m > 5m TTL" if s["idle_gap_s"] >= 285 else "large new payload / model switch"
        print(
            f"  [{ts_s}] step #{s['step']:4d} | uncached={s['uncached_in']:7,d} | cached={s['cached_in']:7,d} "
            f"| {reason} | {s['model']}"
        )

    spikes = sorted(steps, key=lambda s: s["ctx_delta"], reverse=True)
    print("\n--- Top Context-Window Growth Jumps (+tokens added to rolling history) ---")
    for s in spikes[:10]:
        if s["ctx_delta"] < 5000:
            break
        print(
            f"  +{s['ctx_delta']:7,d} tok at step #{s['step']:4d} (ctx -> {s['ctx_total']:7,d}) "
            f"| caused by: {', '.join(s['prev_tools']) or '(system/init)'}"
        )

    t_counts = collections.Counter(t["name"] for t in tools)
    print("\n--- Tool Call Counts ---")
    print("  " + ", ".join(f"{k}={v}" for k, v in t_counts.most_common(12)))
    return 0


def run_live_watch(interval_s: float = 2.0, agy_dir: Path = DEFAULT_AGY_DIR, tz_name: str = "America/Los_Angeles") -> int:
    """Real-time zero-token terminal HUD watching active conversations as steps execute."""
    tz = ZoneInfo(tz_name)
    conv_dir = agy_dir / "conversations"
    seen_max_step: dict[str, int] = {}
    last_active: dict[str, tuple[float, int, str]] = {}  # cid -> (ts_epoch, ctx_tokens, title)
    warned_expiry: set[tuple[str, float]] = set()

    titles, _ = load_conversation_titles_and_parents(agy_dir)
    now_ep = time.time()
    for db_p in conv_dir.glob("*.db"):
        if now_ep - db_p.stat().st_mtime > 3600:
            continue
        try:
            parsed = parse_conversation_db(db_p, min_epoch=int(now_ep - 3600))
            if parsed["llm_steps"]:
                last_s = parsed["llm_steps"][-1]
                seen_max_step[db_p.stem] = int(last_s["step"])
                last_active[db_p.stem] = (float(last_s["ts"]), int(last_s["ctx_total"]), titles.get(db_p.stem, db_p.stem[:8]))
        except Exception:
            pass

    print("=== AGVS LIVE TOKEN & KV-CACHE WATCH HUD (0 API tokens · Ctrl+C to stop) ===")
    print("Watching ~/.gemini/antigravity/conversations/*.db for live LLM calls & >4m10s KV-cache expiry cliffs...\n")
    try:
        while True:
            time.sleep(max(0.5, interval_s))
            titles, _ = load_conversation_titles_and_parents(agy_dir)
            now_ep = time.time()

            for db_p in conv_dir.glob("*.db"):
                if now_ep - db_p.stat().st_mtime > 120:
                    continue
                cid = db_p.stem
                try:
                    parsed = parse_conversation_db(db_p, min_epoch=int(now_ep - 600))
                except Exception:
                    continue
                prev_max = seen_max_step.get(cid, -1)
                new_steps = [s for s in parsed["llm_steps"] if int(s["step"]) > prev_max]
                for s in new_steps:
                    seen_max_step[cid] = int(s["step"])
                    title = titles.get(cid, cid[:8])[:30]
                    last_active[cid] = (float(s["ts"]), int(s["ctx_total"]), title)
                    tot_in = s["uncached_in"] + s["cached_in"]
                    hit = (100.0 * s["cached_in"] / tot_in) if tot_in else 0.0
                    ts_str = dt.datetime.fromtimestamp(s["ts"], tz=tz).strftime("%H:%M:%S")
                    alerts = []
                    if s["uncached_in"] >= KV_CACHE_CLIFF_TOKENS:
                        alerts.append(f"🔥 KV-BUST ({s['uncached_in']/1000:.0f}k uncached after {s['idle_gap_s']//60}m{s['idle_gap_s']%60:02d}s)")
                    if s["ctx_delta"] >= 20_000 and s["step"] > 3:
                        alerts.append(f"📈 +{s['ctx_delta']/1000:.1f}k Jump ({', '.join(s['prev_tools'][-2:])})")
                    alert_str = " | " + " ".join(alerts) if alerts else ""
                    print(
                        f"[{ts_str}] {title:<30} | #{s['step']:<4d} | ctx={tot_in/1000:5.1f}k "
                        f"({hit:4.1f}% cached, +{s['uncached_in']/1000:4.1f}k uncached) | "
                        f"out={s['out_total']:4d} | {s['model']}{alert_str}",
                        flush=True,
                    )

            for cid, (last_ts, ctx_tok, title) in list(last_active.items()):
                idle_s = now_ep - last_ts
                key = (cid, last_ts)
                if KV_CACHE_TTL_WARN_S <= idle_s <= 310 and ctx_tok >= 120_000 and key not in warned_expiry:
                    warned_expiry.add(key)
                    now_str = dt.datetime.now(tz).strftime("%H:%M:%S")
                    print(
                        f"[{now_str}] ⏳ KV-CACHE EXPIRING SOON: '{title}' ({ctx_tok//1000}k ctx) "
                        f"has been idle {int(idle_s)//60}m{int(idle_s)%60:02d}s — ~50s before ~5m cache eviction!",
                        flush=True,
                    )
    except KeyboardInterrupt:
        print("\nStopped live token profiler.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AGVS Zero-Token Local Antigravity Token & KV-Cache Profiler")
    parser.add_argument("--days", type=int, default=7, help="Rolling window in days for summary report (default: 7)")
    parser.add_argument("--inspect", help="Conversation ID prefix or title substring for deep step-by-step leak inspection")
    parser.add_argument("--watch", action="store_true", help="Live real-time terminal HUD tailing active movie/coding chats")
    parser.add_argument("--interval", type=float, default=2.0, help="Poll interval in seconds for --watch (default: 2.0)")
    parser.add_argument("--agy-dir", type=Path, default=DEFAULT_AGY_DIR)
    args = parser.parse_args(argv)

    if args.watch:
        return run_live_watch(interval_s=args.interval, agy_dir=args.agy_dir)
    if args.inspect:
        return run_inspect_chat(args.inspect, agy_dir=args.agy_dir)
    return run_summary_report(days=args.days, agy_dir=args.agy_dir)


if __name__ == "__main__":
    raise SystemExit(main())
