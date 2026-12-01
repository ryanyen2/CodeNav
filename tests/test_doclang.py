"""The doc language: script inference, the helpers built on it, profiles and the workspace setting. Each
helper is pinned for a non-Latin script and for English, which the loop is tuned against."""
from __future__ import annotations

import json

import pytest

from codoc import doclang as dl
from codoc.workspace import config


def test_script_mix_ignores_punctuation_and_digits():
    assert dl.script_mix("索引 123!!! 快照") == {"logographic": 1.0}


def test_chars_per_word_blends_a_mixed_string():
    assert dl.chars_per_word("Index snapshot diff") == dl.SPACED.chars_per_word
    assert dl.chars_per_word("索引快照差异") == dl.LOGOGRAPHIC.chars_per_word
    mixed = dl.chars_per_word("使用 parse_tree 解析")
    assert dl.LOGOGRAPHIC.chars_per_word < mixed < dl.SPACED.chars_per_word


def test_norm_key_is_unchanged_for_ascii():
    assert dl.norm_key("  Index   Snapshot  Diff ") == "index snapshot diff"
    assert dl.norm_key(None) == ""


def test_norm_key_folds_full_width_forms():
    """An IME's full-width forms look identical to their ASCII twins."""
    assert dl.norm_key("解析（快照）") == dl.norm_key("解析(快照)")
    assert dl.norm_key("Ｐａｒｓｅ") == dl.norm_key("Parse")
    assert dl.norm_key("索引，快照") == dl.norm_key("索引,快照")


def test_norm_key_does_not_fold_simplified_and_traditional():
    assert dl.norm_key("程式碼") != dl.norm_key("代码")


def test_char_budget_is_identity_for_latin_and_scales_for_cjk():
    assert dl.char_budget(400, "an English commit subject line") == 400
    assert dl.char_budget(400, "中文提交说明") < 200
    assert dl.char_budget(400, "") == 400        # no letters ⇒ no rescale


def test_char_budget_scales_a_minimum_too():
    assert dl.char_budget(12, "fix bug") == 12
    assert dl.char_budget(12, "修复缓存过期竞态") == 4


@pytest.mark.parametrize("tag,expected", [
    ("zh", "zh-Hans"),          # bare zh → the majority variant
    ("zh-Hans", "zh-Hans"),
    ("ZH_hans_CN", "zh-Hans"),  # over-specific locale, wrong case, underscores
    ("zh-TW", "zh-Hant"),
    ("zh-Hant-HK", "zh-Hant"),
    ("ja", "ja"),
    ("ko", "ko"),
    ("", "en"),
    (None, "en"),
])
def test_resolve_tags(tag, expected):
    assert dl.resolve(tag).code == expected


def test_unknown_tag_resolves_to_a_usable_generic_profile():
    lang = dl.resolve("nb")
    assert lang.code == "nb"
    assert not lang.is_default
    assert lang.script is dl.SPACED
    assert dl.prompt_directive(lang)


def test_generic_profile_knows_thai_is_unspaced():
    assert dl.resolve("th").script is dl.UNSPACED_ALPHA


def test_english_directive_is_empty():
    """An English repo's prompts stay byte-identical, so their cache holds."""
    assert dl.prompt_directive(dl.resolve("en")) == ""


def test_directive_names_the_language_and_protects_identifiers():
    d = dl.prompt_directive(dl.resolve("zh-Hans"))
    assert "简体中文" in d
    assert "Never translate code" in d
    assert "4 to 12 characters" in d
    assert "Not an English-ordered stack of modifiers" in d


def test_code_agent_directive_exempts_the_source_code():
    d = dl.prompt_directive(dl.resolve("zh-Hans"), for_code_agent=True)
    assert "Source code is not translated" in d
    assert "codoc_reflect" in d
    assert "JSON" not in d


def test_directive_offers_safe_quotation_marks():
    assert "「」" in dl.prompt_directive(dl.resolve("ja"))


@pytest.fixture
def codoc_dir(tmp_path):
    d = tmp_path / ".codoc"
    d.mkdir(parents=True)
    return d


def test_defaults_to_english_with_no_config(codoc_dir):
    assert dl.workspace_doc_language(codoc_dir).code == "en"
    assert dl.workspace_doc_language(None).code == "en"


def test_reads_the_committed_setting(codoc_dir):
    config.write_config(codoc_dir, doc_language="zh-Hans")
    assert dl.workspace_doc_language(codoc_dir).code == "zh-Hans"


def test_env_var_overrides_the_committed_setting(codoc_dir, monkeypatch):
    config.write_config(codoc_dir, doc_language="zh-Hans")
    monkeypatch.setenv(dl.ENV_VAR, "ja")
    assert dl.workspace_doc_language(codoc_dir).code == "ja"


def test_blank_env_var_does_not_override(codoc_dir, monkeypatch):
    config.write_config(codoc_dir, doc_language="zh-Hans")
    monkeypatch.setenv(dl.ENV_VAR, "   ")
    assert dl.workspace_doc_language(codoc_dir).code == "zh-Hans"


def test_write_config_merges_and_stays_readable(codoc_dir):
    config.write_config(codoc_dir, doc_language="zh-Hans")
    config.write_config(codoc_dir, some_other_setting=7)
    raw = config.config_path(codoc_dir).read_text(encoding="utf-8")
    assert json.loads(raw) == {"doc_language": "zh-Hans", "some_other_setting": 7}


def test_corrupt_config_degrades_to_the_default(codoc_dir):
    config.config_path(codoc_dir).write_text("{not json", encoding="utf-8")
    assert config.read_config(codoc_dir) == {}
    assert dl.workspace_doc_language(codoc_dir).code == "en"


def test_chinese_gets_a_register_rule_like_every_other_cjk_language():
    for tag in ("zh-Hans", "zh-Hant"):
        rule = dl.resolve(tag).prose_rule
        assert "白话" in rule or "白話" in rule
        assert "书面语" in rule or "書面語" in rule
        assert "翻译腔" in rule or "翻譯腔" in rule
        assert "进行" in rule or "進行" in rule          # the light verbs to drop
        assert "被" in rule                              # the passive rule
    assert "。，；：、「」《》" in dl.resolve("zh-Hans").prose_rule
    assert "である" in dl.resolve("ja").prose_rule
