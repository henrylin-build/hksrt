"""Tests for Whisper & Qwen3-ForcedAligner word-level segmentation and punctuation reattachment."""

from __future__ import annotations

from backend.config import get_asr_backend
from backend.segmentation import (
    _split_segment_by_words,
    reattach_punctuation_to_aligned_words,
)


def test_word_segmentation_respects_sentences_english_subwords_and_cjk_pauses():
    # 1. Merge split English BPE tokens ("P"+"ost,", "Pod"+"cast。") and never glue across "。"
    words = [
        {"word": " 約", "start": 0.0, "end": 0.2},
        {"word": "會", "start": 0.2, "end": 0.4},
        {"word": "好", "start": 0.4, "end": 0.6},
        {"word": "投", "start": 0.6, "end": 0.8},
        {"word": "契,", "start": 0.8, "end": 1.0},
        {"word": "但", "start": 1.2, "end": 1.4},
        {"word": "係", "start": 1.4, "end": 1.5},
        {"word": "唔", "start": 1.5, "end": 1.7},
        {"word": "想", "start": 1.7, "end": 1.9},
        {"word": "再見", "start": 1.9, "end": 2.2},
        {"word": "你。", "start": 2.2, "end": 2.6},
        {"word": "最", "start": 2.8, "end": 3.0},
        {"word": "近", "start": 3.0, "end": 3.2},
        {"word": "Th", "start": 3.2, "end": 3.3},
        {"word": "read", "start": 3.3, "end": 3.4},
        {"word": "有", "start": 3.4, "end": 3.6},
        {"word": "個", "start": 3.6, "end": 3.7},
        {"word": "P", "start": 3.7, "end": 3.8},
        {"word": "ost,", "start": 3.8, "end": 4.0},
        {"word": "變", "start": 4.2, "end": 4.4},
        {"word": "咗", "start": 4.4, "end": 4.6},
        {"word": "做", "start": 4.6, "end": 4.7},
        {"word": "Pod", "start": 4.7, "end": 4.9},
        {"word": "cast。", "start": 4.9, "end": 5.2},
    ]
    pieces = _split_segment_by_words(words, max_chars=18)
    texts = [t for _, _, t in pieces]
    assert texts[0] == "約會好投契,"
    assert texts[1] == "但係唔想再見你。"
    assert "Thread" in texts[2] and "Post," in texts[2]
    assert "Podcast。" in texts[3]

    # 2. Split on Whisper's CJK leading-space clause breaks
    words_cjk_space = [
        {"word": " 唔", "start": 0.0, "end": 0.1},
        {"word": "係", "start": 0.1, "end": 0.2},
        {"word": "因為", "start": 0.2, "end": 0.4},
        {"word": "你", "start": 0.4, "end": 0.5},
        {"word": "講得", "start": 0.5, "end": 0.8},
        {"word": "好", "start": 0.8, "end": 1.0},
        {"word": "精彩", "start": 1.0, "end": 1.4},
        {"word": " 而", "start": 1.48, "end": 1.6},
        {"word": "係", "start": 1.6, "end": 1.7},
        {"word": "因為", "start": 1.7, "end": 1.9},
        {"word": "你", "start": 1.9, "end": 2.0},
        {"word": "走", "start": 2.0, "end": 2.2},
        {"word": "嗰陣", "start": 2.2, "end": 2.5},
    ]
    pieces2 = _split_segment_by_words(words_cjk_space, max_chars=18)
    assert [t for _, _, t in pieces2] == ["唔係因為你講得好精彩", "而係因為你走嗰陣"]

    # 3. Keep English phrase together instead of splitting mid-phrase
    words_eng_phrase = [
        {"word": " 完", "start": 0.0, "end": 0.2},
        {"word": "場", "start": 0.2, "end": 0.4},
        {"word": "之後", "start": 0.4, "end": 0.7},
        {"word": "就要", "start": 0.7, "end": 1.0},
        {"word": "收到", "start": 1.0, "end": 1.3},
        {"word": "一句", "start": 1.3, "end": 1.6},
        {"word": "We", "start": 1.6, "end": 1.8},
        {"word": " should", "start": 1.8, "end": 2.0},
        {"word": " do", "start": 2.0, "end": 2.2},
        {"word": " this", "start": 2.2, "end": 2.4},
        {"word": " again。", "start": 2.4, "end": 2.8},
    ]
    pieces3 = _split_segment_by_words(words_eng_phrase, max_chars=18)
    assert [t for _, _, t in pieces3] == ["完場之後就要收到一句", "We should do this again。"]


def test_english_word_segmentation_keeps_words_intact():
    en_words = [
        {"word": " Welcome", "start": 0.0, "end": 0.3},
        {"word": " to", "start": 0.3, "end": 0.4},
        {"word": " Hong", "start": 0.4, "end": 0.6},
        {"word": " Kong.", "start": 0.6, "end": 0.9},
        {"word": " Today", "start": 1.1, "end": 1.4},
        {"word": " we", "start": 1.4, "end": 1.5},
        {"word": " are", "start": 1.5, "end": 1.6},
        {"word": " testing", "start": 1.6, "end": 1.9},
        {"word": " English", "start": 1.9, "end": 2.2},
        {"word": " sub", "start": 2.2, "end": 2.3},
        {"word": "titles.", "start": 2.3, "end": 2.6},
    ]
    pieces = _split_segment_by_words(en_words, max_chars=22)
    assert [t for _, _, t in pieces] == ["Welcome to Hong Kong.", "Today we are testing English subtitles."]


def test_qwen3_asr_forced_aligner_punctuation_reattachment():
    assert get_asr_backend("mlx-community/Qwen3-ASR-1.7B-8bit") == "qwen3_asr"
    assert get_asr_backend("WinsonLi/whisper-large-v3-cantonese-mlx-4bit") == "whisper"

    punct_text = "約會完覺得好投契，但係對方唔想再見你。最近Threads上面有一個Post。"
    aligned = [
        {"text": "約", "start_time": 0.0, "end_time": 0.15},
        {"text": "會", "start_time": 0.15, "end_time": 0.30},
        {"text": "完", "start_time": 0.30, "end_time": 0.45},
        {"text": "覺", "start_time": 0.45, "end_time": 0.60},
        {"text": "得", "start_time": 0.60, "end_time": 0.72},
        {"text": "好", "start_time": 0.72, "end_time": 0.85},
        {"text": "投", "start_time": 0.85, "end_time": 1.00},
        {"text": "契", "start_time": 1.00, "end_time": 1.15},
        {"text": "但", "start_time": 1.30, "end_time": 1.42},
        {"text": "係", "start_time": 1.42, "end_time": 1.54},
        {"text": "對", "start_time": 1.54, "end_time": 1.66},
        {"text": "方", "start_time": 1.66, "end_time": 1.78},
        {"text": "唔", "start_time": 1.78, "end_time": 1.92},
        {"text": "想", "start_time": 1.92, "end_time": 2.06},
        {"text": "再", "start_time": 2.06, "end_time": 2.20},
        {"text": "見", "start_time": 2.20, "end_time": 2.34},
        {"text": "你", "start_time": 2.34, "end_time": 2.52},
        {"text": "最", "start_time": 2.75, "end_time": 2.90},
        {"text": "近", "start_time": 2.90, "end_time": 3.05},
        {"text": "Threads", "start_time": 3.05, "end_time": 3.35},
        {"text": "上", "start_time": 3.35, "end_time": 3.50},
        {"text": "面", "start_time": 3.50, "end_time": 3.65},
        {"text": "有", "start_time": 3.65, "end_time": 3.80},
        {"text": "一", "start_time": 3.80, "end_time": 3.92},
        {"text": "個", "start_time": 3.92, "end_time": 4.05},
        {"text": "Post", "start_time": 4.05, "end_time": 4.35},
    ]
    words = reattach_punctuation_to_aligned_words(punct_text, aligned, time_offset=10.0)
    assert words[7]["word"] == "契，"
    assert words[16]["word"] == "你。"
    assert words[-1]["word"] == "Post。"
    assert words[0]["start"] == 10.0

    pieces = _split_segment_by_words(words, max_chars=18)
    assert [t for _, _, t in pieces] == [
        "約會完覺得好投契，",
        "但係對方唔想再見你。",
        "最近Threads上面有一個Post。",
    ]


def test_cantonese_aspect_particles_never_start_new_line():
    # Regression: "望|住" and code-switched "keep|住" must never be split across cues
    sentence1 = list("事關醫生長時間都會望住鮮血同器官工作")
    words1 = [
        {"word": ch, "start": i * 0.15, "end": (i + 1) * 0.15}
        for i, ch in enumerate(sentence1)
    ]
    pieces1 = _split_segment_by_words(words1, max_chars=12)
    texts1 = [t for _, _, t in pieces1]
    assert len(texts1) == 2
    assert not texts1[1].startswith("住"), f"Unexpected split before 住: {texts1}"
    assert any("望住" in t for t in texts1), f"望住 was split across lines: {texts1}"

    words2 = [
        {"word": ch, "start": i * 0.12, "end": (i + 1) * 0.12}
        for i, ch in enumerate(
            ["你", "隻", "眼", "係", "可", "以", "keep", "住", "原", "本", "景", "象", "嘅", "殘", "影", "0.", "幾", "秒"]
        )
    ]
    pieces2 = _split_segment_by_words(words2, max_chars=12)
    texts2 = [t for _, _, t in pieces2]
    assert all(not t.startswith("住") for t in texts2), f"Unexpected split before 住: {texts2}"
    assert any("keep住" in t or "keep 住" in t for t in texts2), f"keep住 was split across lines: {texts2}"


def test_reattach_punctuation_preserves_symbols_quotes_and_single_offset():
    from backend.models import GlossaryData
    from backend.segmentation import segments_to_cues

    aligned = [
        {"text": "升", "start_time": 0.0},
        {"text": "咗", "start_time": 0.1, "end_time": 0.2},
        {"text": "50", "start_time": 0.2, "end_time": 0.4},
        {"text": "呀", "start_time": 0.4, "end_time": 0.5},
        {"text": "100", "start_time": 0.6, "end_time": 0.8},
    ]
    out = reattach_punctuation_to_aligned_words("升咗50%呀 $100", aligned, time_offset=10.0)
    joined = "".join(w["word"] for w in out)
    assert "50%" in joined
    assert "$100" in joined
    # Missing end_time on token 0 must NOT double-add time_offset=10.0
    assert out[0]["start"] == 10.0
    assert out[0]["end"] < 11.0

    # Paired straight quotes stay attached cleanly around quoted word
    q_aligned = [
        {"text": "佢", "start_time": 0.0, "end_time": 0.1},
        {"text": "話", "start_time": 0.1, "end_time": 0.2},
        {"text": "你好", "start_time": 0.2, "end_time": 0.5},
    ]
    q_out = reattach_punctuation_to_aligned_words('佢話"你好"', q_aligned, time_offset=0.0)
    assert q_out[1]["word"] == "話"
    assert q_out[2]["word"] == '"你好"'

    # Negative word timestamps clamp safely without Pydantic ValidationError
    cues = segments_to_cues(
        [{"start": -0.2, "end": 1.0, "text": "你好", "words": [{"word": "你", "start": -0.1, "end": 0.2}, {"word": "好", "start": 0.2, "end": 0.6}]}],
        GlossaryData(use_builtin_hk_fixes=False),
    )
    assert len(cues) == 1
    assert cues[0].start >= 0.0
