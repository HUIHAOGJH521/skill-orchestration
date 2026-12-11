#!/usr/bin/env python3
"""Print a lightweight skill catalog from SKILL.md frontmatter only."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from skilllib import configure_stdio, format_catalog, load_roots


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description="Index SKILL.md frontmatter without reading bodies.")
    parser.add_argument("paths", nargs="+", help="Skill file, skill directory, or skills root")
    parser.add_argument("--json", action="store_true", help="Print JSON records")
    args = parser.parse_args(argv)
    roots = [Path(path) for path in args.paths]
    records, notes = load_roots(roots)
    for note in notes:
        print(note, file=sys.stderr)
    if args.json:
        json.dump([record.to_dict() for record in records], sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_catalog(records))
    if notes and not records:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
