"""Compatibility shim. The frontmatter contract lives in core.schema.

scripts/doctor.py and scripts/index_skills.py call the kernel. Do not add a
second validator here.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.doctor import diagnose, doctor_files  # noqa: E402,F401
from core.schema import (  # noqa: E402,F401
    SkillFrontmatter,
    SkillL1View,
    SkillMeta,
    load_skill_file,
    parse_frontmatter,
    split_frontmatter,
)

__all__ = [
    "SkillFrontmatter",
    "SkillL1View",
    "SkillMeta",
    "diagnose",
    "doctor_files",
    "load_skill_file",
    "parse_frontmatter",
    "split_frontmatter",
]
