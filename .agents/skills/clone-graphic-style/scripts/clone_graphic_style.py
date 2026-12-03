#!/usr/bin/env python3
"""Thin CLI wrapper over `agvs_core.style_extractor`."""

import sys
from pathlib import Path

STUDIO_ROOT = Path(__file__).resolve().parents[4]
if str(STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(STUDIO_ROOT))

from agvs_core.style_extractor import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
