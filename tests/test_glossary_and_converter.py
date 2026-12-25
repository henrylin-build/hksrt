"""Tests for HK Cantonese glossary normalization, lexicon hygiene, spoken/written conversion, and shared LLM runner."""

from __future__ import annotations

import pytest

from backend.converter import (
    SPOKEN_TO_WRITTEN_PHRASES,
    WRITTEN_TO_SPOKEN_PHRASES,
    _build_direct_translate_system_prompt,
    convert_cues,
    convert_text_rules,
    resolve_translation_target,
)
from backend.glossary import (
    BUILTIN_HK_SPOKEN_FIXES,
    BUILTIN_HK_WRITTEN_FIXES,
    apply_glossary_text,
    build_whisper_initial_prompt,
)
from backend.models import GlossaryData, GlossaryRule, SubtitleCue


def test_hk_traditional_and_safe_cantonese_fixes():
    g = GlossaryData(
        use_builtin_hk_fixes=True,
        prompt_hints=["銅鑼灣", "OpenAI"],
        rules=[
            GlossaryRule(id="r1", source="open ai", target="OpenAI", case_sensitive=False, enabled=True),
        ],
    )
    text = "佢地系咪喺度食野？呢个系统同关系完全冇问题，用 open ai 好方便。"
    out = apply_glossary_text(text, g, is_written=False, strip_trailing_punct=True)
    assert "佢哋" in out
    assert "係咪" in out
    assert "食嘢" in out
    assert "呢個系統" in out
    assert "關係" in out
    assert "冇問題" in out
    assert "OpenAI" in out
    assert not out.endswith("。")


def test_whisper_prompt_includes_hk_hints():
    g = GlossaryData(prompt_hints=["旺角", "茶餐廳", "ViuTV"], rules=[])
    prompt = build_whisper_initial_prompt(g, target_style="spoken")
    assert "香港廣東話" in prompt
    assert "旺角" in prompt
    assert "ViuTV" in prompt


def test_spoken_written_roundtrip_rules():
    g = GlossaryData(use_builtin_hk_fixes=True)
    spoken = "佢哋而家喺屋企食緊飯，唔係去旺角睇戲。"
    written = convert_text_rules(spoken, "spoken_to_written", glossary=g)
    assert "他們" in written
    assert "現在" in written
    assert "家裏" in written
    assert "正在吃" in written
    assert "不是" in written
    assert "看電影" in written

    back_to_spoken = convert_text_rules("我們明天一起去旺角吃飯", "written_to_spoken", glossary=g)
    assert "我哋" in back_to_spoken
    assert "聽日" in back_to_spoken
    assert "一齊" in back_to_spoken
    assert "食飯" in back_to_spoken


def test_convert_cues_preserves_timestamps():
    cues = [SubtitleCue(id="c1", start=1.2, end=3.4, spoken_text="佢哋唔係喺呢度")]
    out = convert_cues(cues, direction="spoken_to_written", engine="rules")
    assert len(out) == 1
    assert out[0].start == 1.2
    assert out[0].end == 3.4
    assert "他們" in out[0].written_text
    assert "不是" in out[0].written_text


def test_direct_multilingual_translation_resolution_and_prompt():
    short, instr, field = resolve_translation_target("ja")
    assert short == "日文"
    assert "Japanese" in instr
    assert field == "translated_text"

    short_en, _, field_en = resolve_translation_target("en")
    assert short_en == "英文"
    assert field_en == "english_text"

    short_custom, instr_custom, field_custom = resolve_translation_target("Italian")
    assert short_custom == "Italian"
    assert "Italian" in instr_custom
    assert field_custom == "translated_text"

    prompt = _build_direct_translate_system_prompt(instr, GlossaryData(prompt_hints=["Anta", "Xtep"]))
    assert "Japanese" in prompt
    assert "Anta, Xtep" in prompt


def test_lexicon_hygiene_zero_noop_rules():
    for table in (
        BUILTIN_HK_SPOKEN_FIXES,
        BUILTIN_HK_WRITTEN_FIXES,
        SPOKEN_TO_WRITTEN_PHRASES,
        WRITTEN_TO_SPOKEN_PHRASES,
    ):
        assert not [pair for pair in table if pair[0] == pair[1]]


def test_shared_llm_runner_and_lexicon_separation(monkeypatch: pytest.MonkeyPatch):
    """Verify backend/llm.py helpers, batched fallback/context behavior, and separated lexicon tables."""
    import backend.llm as llm_mod
    from backend.lexicon import (
        HK_GENERAL_TYPO_PATTERNS,
        HK_SPOKEN_COLLOQUIAL_PATTERNS,
        SPOKEN_TO_WRITTEN_PHRASES_SORTED,
    )
    from backend.proofreader import proofread_text_rules

    assert len(BUILTIN_HK_SPOKEN_FIXES) > 50
    assert len(SPOKEN_TO_WRITTEN_PHRASES_SORTED) > 100
    assert len(HK_GENERAL_TYPO_PATTERNS) > 20
    assert len(HK_SPOKEN_COLLOQUIAL_PATTERNS) > 10
    assert proofread_text_rules("無問題，大慨如此", is_written=True) == "無問題，大概如此"
    assert proofread_text_rules("無問題，大慨係咁", is_written=False) == "冇問題，大概係咁"

    raw_1d = "<think>let me check...</think>\n```json\n[\"Anta\", \"Xtep\"]\n```"
    assert llm_mod.strip_thinking_tags(raw_1d).startswith("```json")
    assert llm_mod.extract_json_string_list(raw_1d, 2) == ["Anta", "Xtep"]
    assert llm_mod.extract_json_string_list(raw_1d, 3) is None

    raw_2d = "<think>pick highlights</think> [[\"17%\"], [], [\"Anta\", \"Xtep\"]]"
    assert llm_mod.extract_json_string_matrix(raw_2d, 3) == [["17%"], [], ["Anta", "Xtep"]]

    class LegacyTokenizer:
        def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
            return f"PROMPT:{len(messages)}"

    assert llm_mod.apply_chat_template_safe(LegacyTokenizer(), [{"role": "user", "content": "hi"}]) == "PROMPT:1"

    responses = iter([
        '["LINE_1", "LINE_2"]',
        "NOT VALID JSON AT ALL",
    ])
    seen_prev_lens: list[int] = []

    monkeypatch.setattr(llm_mod, "get_mlx_llm", lambda _mid: ("mock_model", LegacyTokenizer()))
    monkeypatch.setattr(llm_mod, "_generate_text", lambda _m, _t, _p, _mt: next(responses))

    out = llm_mod.run_batched_llm_json(
        ["a", "b", "c", "d"],
        model_id="mock/model",
        system_prompt="sys",
        build_user_prompt=lambda batch, prev: (seen_prev_lens.append(len(prev)) or str(batch)),
        batch_size=2,
        max_tokens_fn=lambda _b: 128,
        parse_fn=llm_mod.extract_json_string_list,
        fallback_fn=lambda batch: [f"FALLBACK_{x}" for x in batch],
    )
    assert seen_prev_lens == [0, 2]
    assert out == ["LINE_1", "LINE_2", "FALLBACK_c", "FALLBACK_d"]


def test_pure_standard_written_chinese_preset_and_prompt():
    from backend.converter import (
        _build_pure_written_system_prompt,
        convert_text_rules,
        resolve_translation_target,
    )

    short, instr, dest = resolve_translation_target("zh-Hant")
    assert short == "純中文書面語"
    assert dest == "translated_text"
    assert "Hong Kong and Taiwan" in instr

    prompt = _build_pure_written_system_prompt()
    assert "香港與台灣" in prompt
    assert "嚴禁任何中英夾雜" in prompt
    assert "keep住" in prompt

    # Improved Cantonese rules phrase mapping ("咁點解" -> "那麼為什麼", not "這麼為什麼")
    assert convert_text_rules("咁點解入手術室醫生", direction="spoken_to_written") == "那麼為什麼入手術室醫生"
