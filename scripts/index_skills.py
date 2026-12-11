#!/usr/bin/env python3
"""Forward to the kernel index. Frontmatter rules live in core.schema."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.embedded.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(["index", *sys.argv[1:]]))
