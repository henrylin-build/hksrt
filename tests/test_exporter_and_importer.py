"""Tests for SRT/VTT/ASS/TXT export, SRT/VTT parsing/import, and 8-mode cue text resolution."""

from __future__ import annotations

from backend.config import STYLE_META, get_style_filename_tag
from backend.exporter import (
    decode_subtitle_bytes,
    export_ass,
    export_srt,
    export_txt,
    export_vtt,
    parse_srt_vtt,
    resolve_cue_text,
)
from backend.models import StyleMode, SubtitleCue, resolve_cue_lines


def test_cues_export_formats():
    cues = [
        SubtitleCue(
            id="c1",
            start=0.5,
            end=2.75,
            spoken_text="大家好，歡迎返到嚟香港",
            written_text="大家好，歡迎回到香港",
        ),
        SubtitleCue(
            id="c2",
            start=3.0,
            end=5.2,
            spoken_text="今日同大家介紹一間茶餐廳",
            written_text="今天向大家介紹一間茶餐廳",
        ),
    ]
    srt_spoken = export_srt(cues, StyleMode.SPOKEN)
    assert "00:00:00,500 --> 00:00:02,750" in srt_spoken
    assert "歡迎返到嚟香港" in srt_spoken

    vtt_written = export_vtt(cues, StyleMode.WRITTEN)
    assert vtt_written.startswith("WEBVTT")
    assert "00:00:00.500 --> 00:00:02.750" in vtt_written
    assert "歡迎回到香港" in vtt_written

    srt_bilingual = export_srt(cues, StyleMode.BILINGUAL)
    assert "大家好，歡迎返到嚟香港\n大家好，歡迎回到香港" in srt_bilingual

    ass = export_ass(cues, StyleMode.BILINGUAL)
    assert "PingFang HK" in ass
    assert "大家好，歡迎返到嚟香港\\N大家好，歡迎回到香港" in ass

    txt = export_txt(cues, StyleMode.SPOKEN)
    assert len(txt.strip().splitlines()) == 2


def test_bilingual_and_translated_srt_exports():
    cues = [
        SubtitleCue(
            id="e1",
            start=0.0,
            end=2.5,
            spoken_text="我哋今日去香港用HKSRT",
            english_text="I don't think a lot of people know ChatGPT works in Hong Kong with HKSRT",
            translated_text="ナイキの中華圏売上が減少した",
        ),
    ]
    srt_en = export_srt(cues, StyleMode.ENGLISH)
    assert "I don't think a lot of people know ChatGPT" in srt_en
    assert "我哋今日" not in srt_en

    srt_spoken_en = export_srt(cues, StyleMode.SPOKEN_EN)
    assert "我哋今日去香港用HKSRT\nI don't think a lot of people know ChatGPT works in Hong Kong with HKSRT" in srt_spoken_en

    srt_tr = export_srt(cues, StyleMode.TRANSLATED, source_language="en")
    assert "ナイキの中華圏売上が減少した" in srt_tr
    assert "ChatGPT" not in srt_tr

    srt_bi = export_srt(cues, StyleMode.SOURCE_TRANSLATED, source_language="en")
    assert (
        "I don't think a lot of people know ChatGPT works in Hong Kong with HKSRT\n"
        "ナイキの中華圏売上が減少した"
    ) in srt_bi


def test_parse_srt_and_vtt_importers():
    # 1. UTF-8 BOM English SRT with HTML tags & entities
    en_srt = (
        "\ufeff1\r\n"
        "00:00:00,500 --> 00:00:02,750\r\n"
        "<i>Anta</i> &amp; Xtep grew fast\r\n\r\n"
        "2\r\n"
        "00:00:02,800 --> 00:00:05,100\r\n"
        "on a constant currency basis.\r\n"
    )
    cues_en, style_en = parse_srt_vtt(decode_subtitle_bytes(en_srt.encode("utf-8-sig")), target_style="auto")
    assert style_en == StyleMode.ENGLISH
    assert len(cues_en) == 2
    assert cues_en[0].start == 0.5
    assert cues_en[0].end == 2.75
    assert cues_en[0].english_text == "Anta & Xtep grew fast"
    assert cues_en[1].english_text == "on a constant currency basis."

    # 2. WebVTT with NOTE, STYLE, short MM:SS.mmm timestamps, and cue settings (bilingual 2-line)
    bilingual_vtt = (
        "WEBVTT\n"
        "Kind: captions\n\n"
        "NOTE comment block to skip\n\n"
        "STYLE\n::cue { color: white; }\n\n"
        "00:01.200 --> 00:03.500 align:center line:90%\n"
        "香港創作者本機字幕\n"
        "Local subtitles for HK creators\n\n"
        "00:04.000 --> 00:06.250\n"
        "支援雙語匯入\n"
        "Supports bilingual import\n"
    )
    cues_bi, style_bi = parse_srt_vtt(bilingual_vtt, target_style="auto")
    assert style_bi == StyleMode.SPOKEN_EN
    assert len(cues_bi) == 2
    assert cues_bi[0].start == 1.2
    assert cues_bi[0].end == 3.5
    assert cues_bi[0].spoken_text == "香港創作者本機字幕"
    assert cues_bi[0].english_text == "Local subtitles for HK creators"

    # 3. Big5-encoded Cantonese SRT
    hk_srt = "1\n00:00:00,000 --> 00:00:01,800\n今日香港天氣好好\n"
    cues_hk, style_hk = parse_srt_vtt(decode_subtitle_bytes(hk_srt.encode("big5")), target_style="auto")
    assert style_hk == StyleMode.SPOKEN
    assert len(cues_hk) == 1
    assert cues_hk[0].spoken_text == "今日香港天氣好好"


def test_resolve_cue_lines_all_8_modes_and_parity():
    """Verify canonical resolve_cue_lines across all 8 StyleModes and both source languages."""
    full_cue = SubtitleCue(
        id="p1",
        start=0.0,
        end=2.0,
        spoken_text="佢哋喺度做緊嘢",
        written_text="他們正在工作",
        english_text="They are working",
        translated_text="彼らは働いています",
    )

    expected_yue = {
        StyleMode.SPOKEN: ("佢哋喺度做緊嘢", ""),
        StyleMode.WRITTEN: ("他們正在工作", ""),
        StyleMode.ENGLISH: ("They are working", ""),
        StyleMode.BILINGUAL: ("佢哋喺度做緊嘢", "他們正在工作"),
        StyleMode.SPOKEN_EN: ("佢哋喺度做緊嘢", "They are working"),
        StyleMode.WRITTEN_EN: ("他們正在工作", "They are working"),
        StyleMode.TRANSLATED: ("彼らは働いています", ""),
        StyleMode.SOURCE_TRANSLATED: ("佢哋喺度做緊嘢", "彼らは働いています"),
    }
    for mode, expected in expected_yue.items():
        lines = resolve_cue_lines(full_cue, mode, source_language="yue")
        assert lines == expected, f"Mismatch for {mode} (yue)"
        joined = f"{expected[0]}\n{expected[1]}" if expected[1] else expected[0]
        assert resolve_cue_text(full_cue, mode, source_language="yue") == joined
        assert mode.value in STYLE_META

    assert resolve_cue_lines(full_cue, StyleMode.SOURCE_TRANSLATED, source_language="en") == (
        "They are working",
        "彼らは働いています",
    )

    en_only = SubtitleCue(id="p2", start=0.0, end=1.0, english_text="Only English")
    assert resolve_cue_lines(en_only, StyleMode.SPOKEN_EN, source_language="en") == ("Only English", "")
    assert resolve_cue_lines(en_only, StyleMode.WRITTEN_EN, source_language="en") == ("Only English", "")

    same = SubtitleCue(id="p3", start=0.0, end=1.0, spoken_text="香港", written_text="香港")
    assert resolve_cue_lines(same, StyleMode.BILINGUAL) == ("香港", "")


def test_parse_srt_vtt_translated_and_source_translated_modes():
    srt_tr = "1\n00:00:00,000 --> 00:00:02,000\nこんにちは香港\n"
    cues_tr, st_tr = parse_srt_vtt(srt_tr, target_style="translated")
    assert st_tr == StyleMode.TRANSLATED
    assert len(cues_tr) == 1
    assert cues_tr[0].translated_text == "こんにちは香港"

    srt_bi = "1\n00:00:00,000 --> 00:00:02,000\n你好香港\nこんにちは香港\n"
    cues_bi, st_bi = parse_srt_vtt(srt_bi, target_style="source_translated")
    assert st_bi == StyleMode.SOURCE_TRANSLATED
    assert len(cues_bi) == 1
    assert cues_bi[0].spoken_text == "你好香港"
    assert cues_bi[0].translated_text == "こんにちは香港"

    assert get_style_filename_tag("spoken", kind="export") == "粵語口語"
    assert get_style_filename_tag("source_translated", "日文", kind="export") == "雙語對譯_日文"
    assert get_style_filename_tag("source_translated", "日文", kind="burn") == "對譯_日文"
