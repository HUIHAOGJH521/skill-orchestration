from pathlib import Path
import re

import pytest

from adapters.embedded.runtime import make_engine
from core.errors import SkillParseError
from core.retriever import SkillSelection, expand_skills
from core.schema import TrustStatus, load_skill_bytes, split_frontmatter
from tests.factory import write_skill

ROOT = Path(__file__).resolve().parents[1]


def parse(frontmatter: str) -> dict:
    data, _body = split_frontmatter(f"---\n{frontmatter}---\n")
    return data


def test_inline_comments_are_ignored_outside_quotes():
    data = parse(
        "name: a # skill\n"
        'summary: "has # inside" # outer\n'
        "type: policy   # action or policy\n"
        "read_only: true # comment\n"
        "resource_key: repo#api\n"
        'triggers: ["x # y", z] # flow comment\n'
        "anti_triggers:\n"
        '  - "keep # this" # drop this\n'
    )
    assert data["name"] == "a"
    assert data["summary"] == "has # inside"
    assert data["type"] == "policy"
    assert data["read_only"] is True
    assert data["resource_key"] == "repo#api"
    assert data["triggers"] == ["x # y", "z"]
    assert data["anti_triggers"] == ["keep # this"]


def test_block_list_without_indent_keeps_following_keys():
    data = parse("anti_triggers:\n# leading comment\n- first\n\n- \"second\"\ntype: action\nname: after\n")
    assert data["anti_triggers"] == ["first", "second"]
    assert data["type"] == "action"
    assert data["name"] == "after"


def test_bare_dash_item_does_not_break_the_list():
    data = parse("triggers:\n  -\n  - a\nname: after\n")
    assert data["triggers"] == ["a"]
    assert data["name"] == "after"


def test_multiline_plain_scalar():
    data = parse("summary: first part\n  second part # note\nname: a\n")
    assert data["summary"] == "first part second part"
    assert data["name"] == "a"


def test_literal_block_keeps_relative_indent():
    data = parse("summary: |\n  line1\n    nested\n  line3\nname: a\n")
    assert data["summary"] == "line1\n  nested\nline3"
    assert data["name"] == "a"


def test_quote_escapes():
    data = parse(
        "a: 'it''s'\n"
        "b: \"tab\\tquote\\\" slash\\\\\"\n"
        "c: [it's, 'x']\n"
        "d: [\"a\\\"b,c\", 'it''s', \"slash\\\\\"]\n"
    )
    assert data["a"] == "it's"
    assert data["b"] == 'tab\tquote" slash\\'
    assert data["c"] == ["it's", "x"]
    assert data["d"] == ['a"b,c', "it's", "slash\\"]


def test_documented_contract_example_loads(tmp_path: Path):
    doc = (ROOT / "references" / "contract.md").read_text(encoding="utf-8")
    block = re.search(r"```yaml\n(---\n.*?---\n)```", doc, re.S).group(1)
    meta, _body = load_skill_bytes(block.encode("utf-8"), path=tmp_path / "SKILL.md", trust_status=TrustStatus.trusted)
    assert meta.name == "api-security-audit"
    assert meta.type.value == "policy"
    assert meta.execution_mode.value == "llm_only"
    assert meta.entrypoint is None
    assert meta.resource_key is None
    assert meta.anti_triggers == ["不要用于纯前端样式审查"]


def _valid_text(tmp_path: Path, name: str = "demo") -> str:
    path = write_skill(tmp_path / "src", name, summary="中文摘要，用于编码测试。", body="# 正文")
    return path.read_text(encoding="utf-8")


def test_commented_contract_fields_load(tmp_path: Path):
    text = _valid_text(tmp_path)
    assert 'type: "action"' in text and "read_only: true" in text
    text = text.replace('type: "action"', "type: action # step").replace(
        "read_only: true", "read_only: true # no writes"
    )
    meta, _body = load_skill_bytes(text.encode("utf-8"), path=tmp_path / "SKILL.md", trust_status=TrustStatus.trusted)
    assert meta.type.value == "action"
    assert meta.read_only is True


@pytest.mark.parametrize(
    "encode",
    [
        lambda text: text.encode("utf-16"),
        lambda text: ("\ufeff" + text.replace("\n", "\r\n")).encode("utf-8"),
    ],
    ids=["utf16-bom", "utf8-bom-crlf"],
)
def test_supported_encodings_load(tmp_path: Path, encode):
    raw = encode(_valid_text(tmp_path))
    meta, body = load_skill_bytes(raw, path=tmp_path / "SKILL.md", trust_status=TrustStatus.trusted)
    assert meta.summary == "中文摘要，用于编码测试。"
    assert "# 正文" in body
    assert meta.byte_size == len(raw)


def test_gbk_skill_is_a_clear_parse_error(tmp_path: Path):
    raw = _valid_text(tmp_path).encode("gbk")
    with pytest.raises(SkillParseError) as caught:
        load_skill_bytes(raw, path=tmp_path / "SKILL.md", trust_status=TrustStatus.trusted)
    assert "not valid UTF-8" in caught.value.errors[0]
    assert "save SKILL.md as UTF-8" in caught.value.errors[0]


def test_index_keeps_good_skills_next_to_a_bad_encoding(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "good")
    bad = write_skill(root, "bad", summary="坏编码的技能摘要。")
    bad.write_bytes(bad.read_text(encoding="utf-8").encode("gbk"))
    engine = make_engine(tmp_path / "state")
    try:
        engine.trust(root)
        report = engine.index([root])
    finally:
        engine.close()
    assert [meta.name for meta in report.skills] == ["good"]
    assert len(report.invalid) == 1
    assert "bad" in report.invalid[0] and "not valid UTF-8" in report.invalid[0]


def test_expand_reads_utf16_body_and_reports_bad_reference(tmp_path: Path):
    root = tmp_path / "skills"
    path = write_skill(root, "wide", body="宽字符正文")
    path.write_bytes(path.read_text(encoding="utf-8").encode("utf-16"))
    refs = path.parent / "references"
    refs.mkdir()
    (refs / "bad.md").write_bytes("参考".encode("gbk"))
    meta, _body = load_skill_bytes(path.read_bytes(), path=path, trust_status=TrustStatus.trusted)
    selection = SkillSelection(
        skill_name="wide",
        tier="required",
        justification="需要正文",
        needed_references=["references/bad.md"],
    )
    expanded = expand_skills([selection], {"wide": meta}, budget=24000)["wide"]
    assert "宽字符正文" in expanded.text
    assert any("references/bad.md" in item and "not valid UTF-8" in item for item in expanded.unread)


def test_index_cache_is_refreshed_after_a_parser_change(tmp_path: Path):
    root = tmp_path / "skills"
    path = write_skill(root, "cached")
    engine = make_engine(tmp_path / "state")
    try:
        engine.trust(root)
        first = engine.index([root])
        resolved = str(path.resolve())
        sha, meta = engine.store.get_cached(resolved)
        engine.store.put_cached(resolved, sha.split(":", 1)[0], {**meta, "summary": "stale"})
        second = engine.index([root])
        third = engine.index([root])
    finally:
        engine.close()
    assert first.parsed == 1
    assert second.parsed == 1 and second.skills[0].summary != "stale"
    assert third.reused == 1
