"""Tests for Cantonese/English proofreading, reference-script prompts, and keyword highlighting."""

from __future__ import annotations

from backend.highlighter import (
    _build_highlight_system_prompt,
    _sanitize_highlights_for_text,
    highlight_cues,
)
from backend.models import GlossaryData, GlossaryRule, SubtitleCue
from backend.proofreader import _build_proofread_system_prompt, proofread_cues


def test_hk_cantonese_proofreader_fixes_real_homophones():
    cues = [
        SubtitleCue(id="p1", start=0.0, end=1.1, spoken_text="約會員覺得好投契"),
        SubtitleCue(id="p2", start=1.2, end=2.5, spoken_text="好多時將左餐飯變咗做Podcast"),
        SubtitleCue(id="p3", start=2.6, end=4.0, spoken_text="最近Thread上面有一個十幾萬遊覽嘅Post"),
        SubtitleCue(id="p4", start=4.1, end=5.2, spoken_text="對方花晒心思去附約"),
        SubtitleCue(id="p5", start=5.3, end=6.5, spoken_text="太用力想證明自己嘅優料"),
        SubtitleCue(id="p6", start=6.6, end=7.8, spoken_text="你就唔以為係有火花"),
    ]
    fixed, changes = proofread_cues(cues, engine="rules", target_field="spoken_text")
    assert len(changes) == 6
    assert fixed[0].spoken_text == "約會完覺得好投契"
    assert fixed[1].spoken_text == "好多時將嗰餐飯變咗做Podcast"
    assert fixed[2].spoken_text == "最近Threads上面有一個十幾萬瀏覽嘅Post"
    assert fixed[3].spoken_text == "對方花晒心思去赴約"
    assert fixed[4].spoken_text == "太用力想證明自己有料"
    assert fixed[5].spoken_text == "你就誤以為係有火花"


def test_english_proofreader_rules_and_custom_glossary():
    g = GlossaryData(
        rules=[GlossaryRule(id="en1", source="hk srt", target="HKSRT", case_sensitive=False, enabled=True)]
    )
    cues = [
        SubtitleCue(
            id="e1",
            start=0.0,
            end=2.5,
            spoken_text="我哋今日去香港用HKSRT",
            english_text="i dont think alot of people know chatgpt works in hong kong with hk srt .",
        ),
        SubtitleCue(
            id="e2",
            start=2.6,
            end=4.8,
            spoken_text="佢哋唔係好清楚點用",
            english_text="theyre definately gonna recieve an iphone update on youtube",
        ),
    ]
    fixed, changes = proofread_cues(
        cues,
        engine="rules",
        target_field="english_text",
        glossary=g,
        strip_trailing_punct=True,
    )
    assert len(changes) == 2
    assert fixed[0].english_text == "I don't think a lot of people know ChatGPT works in Hong Kong with HKSRT"
    assert fixed[1].english_text == "They're definitely gonna receive an iPhone update on YouTube"


def test_english_continuous_paragraph_casing_and_reference_script_prompt():
    cues = [
        SubtitleCue(
            id="s1",
            start=0.0,
            end=2.0,
            english_text="anta and xtep grew fast",
            raw_text="anta and xtep grew fast,",
        ),
        SubtitleCue(
            id="s2",
            start=2.0,
            end=4.0,
            english_text="on a constant currency basis.",
            raw_text="on a constant currency basis.",
        ),
        SubtitleCue(
            id="s3",
            start=4.0,
            end=6.0,
            english_text="meanwhile bain highlighted jaecoo",
            raw_text="meanwhile bain highlighted jaecoo",
        ),
    ]
    fixed, _ = proofread_cues(
        cues,
        engine="rules",
        target_field="english_text",
        strip_trailing_punct=True,
    )
    assert fixed[0].english_text.startswith("Anta")
    assert fixed[1].english_text == "on a constant currency basis"
    assert fixed[2].english_text.startswith("Meanwhile")

    script = "Anta and Xtep outperformed in constant currency, while Bain highlighted Jaecoo."
    en_prompt = _build_proofread_system_prompt("english_text", reference_script=script)
    assert "CONTINUOUS PARAGRAPH CAPITALIZATION" in en_prompt
    assert "AD-LIB RULE" in en_prompt
    assert "Anta and Xtep" in en_prompt
    assert "Jaecoo" in en_prompt

    zh_prompt = _build_proofread_system_prompt("spoken_text", reference_script="Anta 同 Xtep 業績")
    assert "臨時脫稿" in zh_prompt
    assert "Anta 同 Xtep 業績" in zh_prompt


def test_ai_and_rule_keyword_highlighter():
    cues = [
        SubtitleCue(
            id="h1",
            start=0.0,
            end=2.0,
            english_text="Nike's Greater China sales dropped 17% this quarter",
        ),
        SubtitleCue(
            id="h2",
            start=2.0,
            end=4.0,
            spoken_text="最近Threads上面有十幾萬瀏覽嘅Post好爆紅",
        ),
    ]
    updated_en, cnt_en = highlight_cues(cues[:1], engine="rules", target_field="english_text", max_per_cue=2)
    assert cnt_en == 1
    assert "17%" in updated_en[0].highlights

    updated_hk, cnt_hk = highlight_cues(cues[1:], engine="rules", target_field="spoken_text", max_per_cue=2)
    assert cnt_hk == 1
    assert any(h in ("爆紅", "Threads") for h in updated_hk[0].highlights)

    clean = _sanitize_highlights_for_text(
        "Nike's Greater China sales dropped 17%",
        ["the", "HallucinatedBrand", "greater china", "17%"],
        max_per_cue=2,
    )
    assert clean == ["Greater China", "17%"]

    assert "VERBATIM" in _build_highlight_system_prompt(is_english=True)
    assert "原字不改" in _build_highlight_system_prompt(is_english=False)


def test_english_proofread_capitalizes_after_cantonese_raw_text_and_keeps_empty_cues_empty():
    cues = [
        SubtitleCue(
            id="e1",
            start=0.0,
            end=2.0,
            spoken_text="我哋今日去飲茶。",
            english_text="We went for dim sum today.",
            raw_text="我哋今日去飲茶。",
        ),
        SubtitleCue(
            id="e2",
            start=2.0,
            end=4.0,
            spoken_text="好好味。",
            english_text="it was delicious.",
            raw_text="好好味。",
        ),
        SubtitleCue(
            id="e3",
            start=4.0,
            end=5.0,
            spoken_text="",
            english_text="",
            raw_text="",
        ),
    ]
    out, _ = proofread_cues(cues, engine="rules", target_field="english_text", strip_trailing_punct=True)
    assert out[1].english_text.startswith("It was delicious")
    assert out[2].english_text == ""
