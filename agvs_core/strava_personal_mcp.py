#!/usr/bin/env python3
"""
agvs_core/strava_personal_mcp.py

Local stdio MCP server exposing Alexander's personal Strava v3 API segment highlights,
historical era PR comparisons (2012-2015 Racing Prime vs. Post-2022 Comeback Era),
Garmin Edge 1040 .FIT Firstbeat Stamina fusion, and `ranger-sync` `.MP4` clip matching
to Antigravity Desktop IDE and CLI agents.

Exposed MCP Tools:
  - `strava_auth_status`: Verifies Strava OAuth token health and returns athlete profile + bikes.
  - `get_ride_segment_highlights`: Auto-surfaces PRs (`1st/2nd/3rd`), KOMs, Post-2022 Era PRs,
    watts, HR, VAM, and historical comparisons for any Strava ride (by `activity_id` or `date`).
  - `compare_segment_history`: Pulls all historical attempts on a `segment_id` across eras
    (`all_time_pr`, `prime_2012_2015_best`, `post_2022_era_best`, `most_recent_prior`).
  - `match_segments_to_clips`: Pairs Strava segment `[start_utc, end_utc]` windows directly to
    `ranger-sync` `VIDEO_*.MP4` / `IMG_*.MOV` filenames & `[src_in_s, src_out_s]` timecodes,
    fusing Edge 1040 `.FIT` Firstbeat Stamina (`start% -> end%`) and ready-to-render badge copy.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

STUDIO_ROOT = Path(__file__).resolve().parents[1]
if str(STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(STUDIO_ROOT))

from agvs_core import strava_intel as si  # noqa: E402

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore

mcp = _MCPServerClass(
    name="strava-personal",
    description=(
        "Personal Strava v3 API segment PR/era intelligence, Garmin .FIT Stamina fusion, "
        "and ranger-sync video clip timestamp matcher for Antigravity Video Studio."
    ),
)


@mcp.tool(
    description=(
        "Check Strava OAuth credential/token status in macOS Login Keychain and return "
        "athlete profile, FTP, and registered bikes."
    )
)
def strava_auth_status() -> Dict[str, Any]:
    return si.get_auth_status()


@mcp.tool(
    description=(
        "Fetch Strava segment efforts and automatic storyline highlights (All-Time PRs, "
        "2nd/3rd medals, Post-2022 Era PRs, climbs, watts, HR, VAM) for a ride by "
        "`activity_id` or local `date` (`YYYY-MM-DD`)."
    )
)
def get_ride_segment_highlights(
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    days: int = 14,
    include_history_for_highlights: bool = True,
    refresh: bool = False,
) -> Dict[str, Any]:
    return si.get_ride_segment_highlights(
        activity_id=activity_id,
        date=date,
        days=days,
        include_history_for_highlights=include_history_for_highlights,
        refresh=refresh,
    )


@mcp.tool(
    description=(
        "Compare all historical attempts on a Strava `segment_id` across Alexander's eras: "
        "All-Time PR, 2012-2015 Racing Prime best, Post-March-2022 Comeback Era best/rank, "
        "and most recent prior attempt."
    )
)
def compare_segment_history(
    segment_id: int,
    current_effort_id: Optional[int] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    return si.compare_segment_history(
        segment_id=int(segment_id),
        current_effort_id=current_effort_id,
        refresh=refresh,
    )


@mcp.tool(
    description=(
        "Match Strava segment efforts for an AGVS `project_dir` directly to `ranger-sync` "
        "`.MP4`/`.MOV` clips with exact `[segment_src_in_s, segment_src_out_s]` timecodes, "
        "fused Garmin Edge 1040 `.FIT` Firstbeat Stamina (`start% -> end%`), and localized EN/RU badge text."
    )
)
def match_segments_to_clips(
    project_dir: str,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    include_all_segments: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    return si.match_segments_to_clips(
        project_dir=project_dir,
        activity_id=activity_id,
        date=date,
        include_all_segments=include_all_segments,
        refresh=refresh,
    )


@mcp.tool(
    description=(
        "Idempotently prepend `🎬 4K Video: https://youtu.be/<VIDEO_ID>` as Line 1 of a Strava "
        "activity's description (above Riduck / myWindsock summaries) via PUT /api/v3/activities/{id}."
    )
)
def link_youtube_video_to_strava(
    video_id_or_url: str,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    project_dir: Optional[str] = None,
    new_title: Optional[str] = None,
) -> Dict[str, Any]:
    return si.prepend_youtube_link_to_strava(
        video_id_or_url=video_id_or_url,
        activity_id=activity_id,
        date=date,
        project_dir=project_dir,
        new_title=new_title,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
