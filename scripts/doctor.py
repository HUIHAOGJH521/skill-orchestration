#!/usr/bin/env python3
"""Static checks for a local skill directory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from skilllib import configure_stdio, diagnose, load_roots


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description="Check SKILL.md names, duplicates, and metadata.")
    parser.add_argument("paths", nargs="+", help="Skill file, skill directory, or skills root")
    parser.add_argument("--json", action="store_true", help="Print JSON")
    args = parser.parse_args(argv)
    records, notes = load_roots([Path(path) for path in args.paths])
    errors, warnings = diagnose(records)
    for note in notes:
        warnings.append(note)
    if args.json:
        json.dump(
            {"count": len(records), "errors": errors, "warnings": warnings},
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
    else:
        print(f"skills: {len(records)}")
        print(f"errors: {len(errors)}")
        for item in errors:
            print(f"- {item}")
        print(f"warnings: {len(warnings)}")
        for item in warnings:
            print(f"- {item}")
        if not errors and not warnings:
            print("ok")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
