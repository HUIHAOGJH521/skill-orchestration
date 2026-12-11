import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from skilllib import diagnose, load_skill, split_frontmatter  # noqa: E402


FOLDED = """---
name: agent-reach
description: >
  只读读取各平台内容：搜索、读帖。
  Use when 用户提到链接。
metadata:
  version: "1.6.1"
---
# Agent Reach

正文不应进入 description。
"""

EXTENDED = """---
name: api-security-audit
description: "审查 REST 接口的鉴权与注入风险，并输出可修复清单。"
type: policy
read_only: true
idempotent: true
resource_key: "repo:default"
triggers:
  - "接口安全审查"
  - "API 鉴权"
anti_triggers:
  - "不要用于纯前端 CSS 审查"
conflicts_with: ["quick-draft", "other"]
---
# Audit
"""


class ParseTests(unittest.TestCase):
    def test_folded_description_stops_before_next_key(self):
        data, body, error = split_frontmatter(FOLDED)
        self.assertIsNone(error)
        self.assertEqual(data["name"], "agent-reach")
        self.assertIn("只读读取各平台内容", data["description"])
        self.assertIn("Use when", data["description"])
        self.assertNotIn("正文", data["description"])
        self.assertEqual(data["metadata"]["version"], "1.6.1")
        self.assertIn("# Agent Reach", body)

    def test_extended_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(EXTENDED, encoding="utf-8")
            record = load_skill(path)
        self.assertEqual(record.type, "policy")
        self.assertTrue(record.read_only)
        self.assertEqual(record.triggers, ["接口安全审查", "API 鉴权"])
        self.assertEqual(record.conflicts_with, ["quick-draft", "other"])
        self.assertIsNone(record.parse_error)

    def test_missing_frontmatter(self):
        data, _body, error = split_frontmatter("# No frontmatter\n")
        self.assertIsNone(data)
        self.assertEqual(error, "missing frontmatter")

    def test_real_installed_skills_if_present(self):
        samples = [
            Path.home() / ".agents" / "skills" / "create-skill" / "SKILL.md",
            Path.home() / ".agents" / "skills" / "agent-reach" / "SKILL.md",
        ]
        for path in samples:
            if not path.exists():
                continue
            record = load_skill(path)
            self.assertIsNone(record.parse_error, record.parse_error)
            self.assertTrue(record.name)
            self.assertGreater(len(record.description), 20)


class DoctorTests(unittest.TestCase):
    def test_duplicate_name_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("a", "b"):
                skill = root / folder
                skill.mkdir()
                (skill / "SKILL.md").write_text(
                    "---\nname: same-name\ndescription: one skill used for a duplicate-name check in doctor.\n---\n# Same\n",
                    encoding="utf-8",
                )
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "doctor.py"), "--json", str(root)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertTrue(any("duplicate name" in item for item in payload["errors"]))

    def test_write_skill_without_resource_key_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                "---\nname: writer\ndescription: writes the repo\ntype: action\nread_only: false\nanti_triggers:\n  - \"不要用于只读审查\"\n---\n# W\n",
                encoding="utf-8",
            )
            errors, warnings = diagnose([load_skill(path)])
        self.assertEqual(errors, [])
        self.assertTrue(any("resource_key" in item for item in warnings))


class IndexTests(unittest.TestCase):
    def test_catalog_does_not_include_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "demo"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: 只索引这段摘要。\n---\n# Secret Heading Should Stay Out\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "index_skills.py"), str(skill)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("demo-skill", proc.stdout)
        self.assertNotIn("Secret Heading", proc.stdout)


if __name__ == "__main__":
    unittest.main()
