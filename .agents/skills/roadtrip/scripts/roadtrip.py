#!/usr/bin/env python3
"""Thin CLI shim over `agvs_core.roadtrip_offline`."""

from __future__ import annotations

import os
import sys
from pathlib import Path

STUDIO_ROOT = Path(os.environ.get("ANTIGRAVITY_STUDIO_ROOT", Path(__file__).resolve().parents[4]))
if str(STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(STUDIO_ROOT))

from agvs_core.roadtrip_offline import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
