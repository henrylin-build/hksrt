"""Tests for FFprobe media inspection, WAV/waveform extraction, Pillow rendering, and FFmpeg hardsub burn-in."""

from __future__ import annotations

import subprocess
from pathlib import Path

from backend.audio import (
    burn_in_hardsubs,
    compute_target_resolution,
    compute_waveform,
    extract_audio_wav,
    format_effective_fps_label,
    probe_media,
    render_subtitle_overlay_bytes,
    render_subtitle_overlay_image,
    resolve_target_fps,
)
from backend.config import discover_hk_fonts, get_default_english_font_path
from backend.models import BurnInOptions, StyleMode, SubtitleCue, TextOverlay


def test_audio_probe_extract_waveform_and_hardsub(tmp_path: Path, make_video):
    src_mp4 = make_video("sample.mp4", duration=2.4)
    info = probe_media(src_mp4)
    assert info.has_video is True
    assert info.has_audio is True
    assert info.width == 640
    assert info.height == 360
    assert info.duration >= 2.0

    wav = extract_audio_wav(src_mp4, tmp_path / "audio.wav")
    assert wav.exists() and wav.stat().st_size > 1000

    peaks = compute_waveform(wav, num_bins=50)
    assert len(peaks) == 50
    assert max(peaks) == 1.0

    cues = [
        SubtitleCue(
            id="c1",
            start=0.2,
            end=1.2,
            spoken_text="今日香港天氣好好，我哋一齊去飲茶",
            written_text="今天香港天氣很好，我們一起去飲茶",
        ),
        SubtitleCue(
            id="c2",
            start=1.3,
            end=2.2,
            spoken_text="呢間茶餐廳嘅奶茶真係好正",
            written_text="這間茶餐廳的奶茶真的很棒",
        ),
    ]
    burned = burn_in_hardsubs(
        src_mp4,
        tmp_path / "burned.mp4",
        cues,
        info,
        BurnInOptions(style=StyleMode.BILINGUAL, font_size=36, output_resolution="720p"),
    )
    assert burned.exists() and burned.stat().st_size > 5000
    burned_info = probe_media(burned)
    assert burned_info.has_video is True
    assert burned_info.width == 1280
    assert burned_info.height == 720


def test_burn_in_output_fps_presets_and_quicktime_intent(tmp_path: Path, make_video):
    """Default output_fps='source' keeps source FPS with full-frame-rate QuickTime intent; explicit 60/30 enforce CFR."""
    src_120 = make_video("iphone_120fps.mov", duration=1.5, size="480x854", fps=120)
    info = probe_media(src_120)
    assert info.fps >= 119.0

    cues = [SubtitleCue(id="c1", start=0.1, end=1.2, english_text="Testing 120fps export")]

    out_src = burn_in_hardsubs(
        src_120,
        tmp_path / "out_480p_src.mp4",
        cues,
        info,
        BurnInOptions(style=StyleMode.ENGLISH, font_size=36, output_resolution="480p"),
    )
    src_out_info = probe_media(out_src)
    assert src_out_info.width == 480
    assert src_out_info.height == 854
    assert src_out_info.fps >= 119.0
    assert abs(src_out_info.duration - info.duration) < 0.2
    tags_out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "default=noprint_wrappers=1", str(out_src)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "com.apple.quicktime.full-frame-rate-playback-intent=1" in tags_out

    out_60 = burn_in_hardsubs(
        src_120,
        tmp_path / "out_480p_60fps.mp4",
        cues,
        info,
        BurnInOptions(style=StyleMode.ENGLISH, font_size=36, output_resolution="480p", output_fps="60"),
    )
    info_60 = probe_media(out_60)
    assert 59.0 <= info_60.fps <= 61.0

    out_30 = burn_in_hardsubs(
        src_120,
        tmp_path / "out_480p_30fps.mp4",
        cues,
        info,
        BurnInOptions(style=StyleMode.ENGLISH, font_size=36, output_resolution="480p", output_fps="30"),
    )
    info_30 = probe_media(out_30)
    assert 29.0 <= info_30.fps <= 31.0

    assert resolve_target_fps(120.0, "source") is None
    assert resolve_target_fps(120.0, "60") == 60
    assert resolve_target_fps(120.0, "30") == 30
    assert resolve_target_fps(120.0, "24") == 24
    assert resolve_target_fps(29.97, "source") is None
    assert format_effective_fps_label(120.0, "source") == "120fps"
    assert format_effective_fps_label(120.0, "60") == "60fps"
    assert format_effective_fps_label(29.97, "source") == "29.97fps"


def test_compute_target_resolution_preserves_aspect_ratio():
    assert compute_target_resolution(2160, 3840, "source") == (2160, 3840)
    assert compute_target_resolution(2160, 3840, "4k") == (2160, 3840)
    assert compute_target_resolution(2160, 3840, "1440p") == (1440, 2560)
    assert compute_target_resolution(2160, 3840, "1080p") == (1080, 1920)
    assert compute_target_resolution(2160, 3840, "720p") == (720, 1280)
    assert compute_target_resolution(2160, 3840, "480p") == (480, 854)

    assert compute_target_resolution(1920, 1080, "4k") == (3840, 2160)
    assert compute_target_resolution(1920, 1080, "1440p") == (2560, 1440)
    assert compute_target_resolution(1920, 1080, "1080p") == (1920, 1080)
    assert compute_target_resolution(1920, 1080, "720p") == (1280, 720)
    assert compute_target_resolution(1920, 1080, "480p") == (854, 480)

    assert compute_target_resolution(1080, 1350, "4k") == (2160, 2700)
    assert compute_target_resolution(1080, 1350, "720p") == (720, 900)
    assert compute_target_resolution(1080, 1080, "4k") == (2160, 2160)


def test_western_and_multilingual_font_fallback_rendering():
    fonts = discover_hk_fonts()
    en_fonts = [f for f in fonts if f.get("category") == "english"]
    assert len(en_fonts) >= 1
    en_font_path = get_default_english_font_path()
    assert en_font_path is not None

    en_png = render_subtitle_overlay_bytes(
        640, 360, "Anta & Xtep constant currency", "",
        BurnInOptions(style=StyleMode.ENGLISH, font_path=en_font_path, font_size=44),
    )
    assert len(en_png) > 500

    # Latin-only font path with Cantonese text must safely fall back to CJK font
    cjk_png = render_subtitle_overlay_bytes(
        640, 360, "香港廣東話字幕", "",
        BurnInOptions(style=StyleMode.SPOKEN, font_path=en_font_path, font_size=44),
    )
    assert len(cjk_png) > 500

    # Japanese & Korean font fallback
    ja_png = render_subtitle_overlay_bytes(
        640, 360, "Nike's Greater China sales", "ナイキの中華圏売上",
        BurnInOptions(style=StyleMode.SOURCE_TRANSLATED, font_size=40),
    )
    assert len(ja_png) > 500

    ko_png = render_subtitle_overlay_bytes(
        640, 360, "香港創作者字幕", "홍콩 크리에이터 자막",
        BurnInOptions(style=StyleMode.SOURCE_TRANSLATED, font_size=40),
    )
    assert len(ko_png) > 500


def test_karaoke_pill_emphasis_and_drop_shadow_burn_in(tmp_path: Path, sample_video: Path):
    karaoke_out = burn_in_hardsubs(
        sample_video,
        tmp_path / "karaoke_burned.mp4",
        [
            SubtitleCue(
                id="k1",
                start=0.2,
                end=1.8,
                english_text="Nike sales dropped 17%",
                highlights=["17%"],
            )
        ],
        probe_media(sample_video),
        BurnInOptions(
            style=StyleMode.ENGLISH,
            font_size=44,
            bg_enabled=False,
            bg_opacity=0.0,
            shadow_enabled=True,
            shadow_blur=6,
            karaoke_mode="pill",
        ),
        source_language="en",
    )
    assert karaoke_out.exists() and karaoke_out.stat().st_size > 5000


def test_extra_text_overlays_pillow_and_burn_in(tmp_path: Path, sample_video: Path):
    ov_top = TextOverlay(
        id="ov_top",
        text="Nike 財報重點",
        start=0.0,
        end=None,
        pos_x=0.5,
        pos_y=0.14,
        font_size=64,
        text_color="#FFFFFF",
        bg_enabled=True,
        bg_opacity=0.68,
    )
    ov_corner = TextOverlay(
        id="ov_corner",
        text="@HKSRTStudio",
        start=0.5,
        end=1.5,
        pos_x=0.2,
        pos_y=0.1,
        font_size=36,
        text_color="#FDE047",
    )

    # Pillow renderer composites extra text even when subtitle text is empty
    img = render_subtitle_overlay_image(
        640, 360, "", "", BurnInOptions(), text_overlays=[ov_top, ov_corner],
    )
    assert img.size == (640, 360)
    assert img.getbbox() is not None

    out_mp4 = burn_in_hardsubs(
        sample_video,
        tmp_path / "extra_txt_burned.mp4",
        [SubtitleCue(id="c1", start=0.2, end=1.2, spoken_text="呢句係底部主字幕")],
        probe_media(sample_video),
        BurnInOptions(style=StyleMode.SPOKEN, font_size=44),
        text_overlays=[ov_top, ov_corner],
    )
    assert out_mp4.exists() and out_mp4.stat().st_size > 5000


def test_probe_media_swaps_rotated_portrait_and_handles_zero_avg_fps(monkeypatch, tmp_path: Path):
    import json
    import subprocess

    from backend import media as media_mod

    dummy = tmp_path / "iphone_vertical.mov"
    dummy.write_bytes(b"0000")

    fake_payload = {
        "format": {"duration": "12.5", "size": "4"},
        "streams": [
            {
                "codec_type": "video",
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "0/0",
                "r_frame_rate": "60/1",
                "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}],
            },
            {"codec_type": "audio"},
        ],
    }
    monkeypatch.setattr(media_mod, "_ensure_ffmpeg", lambda: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr(
        media_mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, json.dumps(fake_payload), ""),
    )

    info = media_mod.probe_media(dummy)
    assert info.width == 1080
    assert info.height == 1920
    assert info.fps == 60.0
    assert info.has_video and info.has_audio


def test_karaoke_intervals_monotonic_and_renderer_edge_cases():
    from backend.models import WordTiming
    from backend.renderer import compute_cue_word_intervals, render_subtitle_overlay_image

    # 8 chars in 0.20s must NEVER produce inverted intervals or overflow cue end
    fast_words = [
        WordTiming(word=ch, start=1.0 + i * 0.02, end=1.0 + (i + 1) * 0.025)
        for i, ch in enumerate("香港創作者字幕機")
    ]
    intervals = compute_cue_word_intervals("香港創作者字幕機", 1.0, 1.20, fast_words)
    assert len(intervals) == 8
    for i, (ws, we, w_idx) in enumerate(intervals):
        assert w_idx == i
        assert 1.0 <= ws <= we <= 1.20, f"Inverted or out-of-range interval: {(ws, we)}"
        if i > 0:
            assert ws >= intervals[i - 1][1]

    # Whitespace-only subtitle must still render visible text_overlays, and invalid font_path must fall back cleanly
    ov = TextOverlay(id="ov_ws", text="保留水印", pos_x=0.5, pos_y=0.2, bg_enabled=True, bg_opacity=0.5)
    opts = BurnInOptions(font_path="/nonexistent/corrupt_font.ttf#99", font_size=48)
    img = render_subtitle_overlay_image(640, 360, "   ", "", opts, text_overlays=[ov])
    assert img.getbbox() is not None
