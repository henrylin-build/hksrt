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


def test_burn_in_clips_past_eof_650_cues_fast_and_clamps_straddling_items(
    tmp_path: Path, sample_video: Path
):
    """Issue #1: 650 cues past a 2.0s MP4 must clip cleanly and burn in <2s instead of ~31s."""
    import time

    from backend.burn_in import _prepare_clipped_timeline_inputs
    from backend.models import MediaInfo

    info = probe_media(sample_video)
    assert 1.8 <= info.duration <= 2.2

    # 1. Precise unit assertions for EOF clipping, straddling clamp, zero-duration drop, and duration<=0 fallback
    mixed_cues = [
        SubtitleCue(id="ok", start=0.2, end=1.0, spoken_text="第一句正常"),
        SubtitleCue(id="zero_dur", start=1.1, end=1.1, spoken_text="零時長應被略過"),
        SubtitleCue(id="straddle", start=1.4, end=4.8, spoken_text="跨過片尾要截斷"),
        SubtitleCue(id="at_eof", start=info.duration, end=info.duration + 1.5, spoken_text="剛好片尾應略過"),
        SubtitleCue(id="past_eof", start=10.0, end=14.0, spoken_text="遠超片尾應略過"),
    ]
    mixed_overlays = [
        TextOverlay(id="ov_full", text="全程水印", start=0.0, end=None),
        TextOverlay(id="ov_straddle", text="跨尾花字", start=1.2, end=5.0, animation="pop"),
        TextOverlay(id="ov_past", text="超尾花字", start=info.duration + 0.5, end=info.duration + 3.0),
    ]
    opts = BurnInOptions(style=StyleMode.SPOKEN, subtitle_animation="pop", karaoke_mode="pill")
    dur, clip_end, active_cues, visible_overlays = _prepare_clipped_timeline_inputs(
        mixed_cues, mixed_overlays, info, opts
    )
    assert clip_end == info.duration
    assert dur == info.duration
    assert len(active_cues) == 2
    assert active_cues[0][0] == 0.2 and active_cues[0][1] == 1.0
    assert active_cues[1][0] == 1.4 and active_cues[1][1] == info.duration
    assert [ov.id for ov in visible_overlays] == ["ov_full", "ov_straddle"]

    # Fallback when media_info.duration <= 0 must keep cues unclipped and derive duration from cues
    unknown_info = MediaInfo(duration=0.0, width=640, height=360, fps=24.0)
    fb_dur, fb_clip, fb_cues, fb_ovs = _prepare_clipped_timeline_inputs(
        [SubtitleCue(id="c1", start=0.5, end=5.0, spoken_text="無時長備援")],
        [TextOverlay(id="ov1", text="標題", start=0.0, end=5.0)],
        unknown_info,
        opts,
    )
    assert fb_clip is None
    assert fb_dur == 5.0
    assert len(fb_cues) == 1 and fb_cues[0][1] == 5.0
    assert len(fb_ovs) == 1

    # 2. End-to-end 650-cue animated + karaoke burn-in on 2.0s MP4 must finish well under 2.0s
    cues_650 = [
        SubtitleCue(
            id=f"c_{i:04d}",
            start=round(0.15 + i * 1.4, 3),
            end=round(1.35 + i * 1.4, 3),
            spoken_text=f"香港廣東話第 {i + 1} 句測試字幕",
            english_text=f"Cantonese subtitle cue {i + 1}",
            highlights=["香港"] if i % 2 == 0 else [],
        )
        for i in range(650)
    ]
    overlays_6 = [
        TextOverlay(id="ov_brand", text="@hksrt", start=0.0, end=None, pos_x=0.18, pos_y=0.1, font_size=32),
        TextOverlay(
            id="ov_ai_1",
            text="爆點開場！",
            start=0.4,
            end=4.5,
            animation="slam",
            stroke_width=5,
            outer_stroke_color="#FFFFFF",
            outer_stroke_width=4,
            rotation=-4.0,
        ),
        *[
            TextOverlay(id=f"ov_ai_past_{k}", text=f"超尾 {k}", start=50.0 * k, end=50.0 * k + 2.5, animation="pop")
            for k in range(1, 5)
        ],
    ]

    t0 = time.perf_counter()
    out_mp4 = burn_in_hardsubs(
        sample_video,
        tmp_path / "clipped_650_cues.mp4",
        cues_650,
        info,
        BurnInOptions(
            style=StyleMode.SPOKEN_EN,
            font_size=40,
            subtitle_animation="pop",
            karaoke_mode="pill",
            emphasis_scale=1.2,
        ),
        text_overlays=overlays_6,
    )
    elapsed_s = time.perf_counter() - t0
    assert out_mp4.exists() and out_mp4.stat().st_size > 5000
    assert elapsed_s < 2.0, f"Past-EOF 650-cue burn-in took too long: {elapsed_s:.2f}s"
    out_info = probe_media(out_mp4)
    assert abs(out_info.duration - info.duration) < 0.35


def test_unified_timeline_sweep_exact_parity_and_parallel_pillow_rendering(tmp_path: Path):
    """Issue #1: O((S+O)log(S+O)+B) sweep matches linear scan exactly, and parallel Pillow rendering is race-free."""
    import time

    from PIL import Image

    from backend.burn_in import _execute_render_tasks, _sweep_unified_timeline

    # 1. Exact equivalence vs reference linear scan with overlapping subtitle spans, karaoke intervals & multi-lane overlays
    sub_spans = [
        (0.2, 1.0, 0.2, "第一句", "First", ["第一"], 0),
        (0.6, 1.4, 0.6, "重疊句", "Overlap", [], 1),  # Deliberate overlap: earlier span must win in [0.6, 1.0)
        (1.4, 2.2, 1.4, "第二句", "Second", [], 0),
        (2.2, 2.8, 1.4, "第二句", "Second", [], 1),
        (3.5, 4.2, 3.5, "第三句", "Third", ["第三"], None),
    ]
    ov1 = TextOverlay(id="ov_bg", text="全程水印", start=0.0, end=None)
    ov2 = TextOverlay(id="ov_mid", text="中段花字", start=0.8, end=2.5, animation="pop")
    ov3 = TextOverlay(id="ov_top", text="疊加標籤", start=1.2, end=3.8, animation="slam")
    ov_spans = [
        (0.0, 5.0, ov1),
        (0.8, 2.5, ov2),
        (1.2, 3.8, ov3),
    ]
    boundaries = sorted({
        0.0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.2, 1.4, 1.8, 2.2, 2.5, 2.8, 3.2, 3.5, 3.8, 4.2, 5.0
    })

    swept = _sweep_unified_timeline(boundaries, sub_spans, ov_spans)

    # Reference O(spans * boundaries) linear implementation
    expected = []
    for i in range(len(boundaries) - 1):
        t0, t1 = boundaries[i], boundaries[i + 1]
        if t1 - t0 < 0.01:
            continue
        mid = (t0 + t1) * 0.5
        sub_m = next((sp for sp in sub_spans if sp[0] <= mid < sp[1]), None)
        ovs_m = [(os_t, ov) for os_t, oe_t, ov in ov_spans if os_t <= mid < oe_t]
        expected.append((t0, t1, sub_m, ovs_m))

    assert swept == expected

    # 2. Long-video scale check: 4,800 karaoke spans + 10,000 boundaries + 20 overlays sweeps in < 0.25s
    big_sub_spans = [
        (round(i * 0.75, 3), round((i + 1) * 0.75, 3), round((i // 6) * 4.5, 3), f"字{i}", "", [], i % 6)
        for i in range(4800)
    ]
    big_ov_spans = [
        (float(k * 150), float(k * 150 + 40), TextOverlay(id=f"ov_{k}", text=f"花字{k}", start=float(k * 150), end=float(k * 150 + 40)))
        for k in range(20)
    ]
    big_bounds = sorted({round(i * 0.36, 3) for i in range(10001)})
    t0 = time.perf_counter()
    big_segments = _sweep_unified_timeline(big_bounds, big_sub_spans, big_ov_spans)
    sweep_s = time.perf_counter() - t0
    assert len(big_segments) == len(big_bounds) - 1
    assert sweep_s < 0.25, f"Sorted sweep over 4,800 spans x 10,000 boundaries too slow: {sweep_s:.3f}s"

    # 3. Parallel ThreadPoolExecutor Pillow rendering safety + pixel determinism across repeated runs
    opts = BurnInOptions(
        style=StyleMode.SPOKEN_EN,
        font_size=42,
        subtitle_animation="pop",
        karaoke_mode="pill",
        emphasis_scale=1.2,
    )
    run_a = tmp_path / "par_a"
    run_b = tmp_path / "par_b"
    run_a.mkdir()
    run_b.mkdir()

    def _make_tasks(out_dir: Path):
        return [
            (
                out_dir / f"frame_{i:03d}.png",
                f"香港廣東話字幕 {i} 8GB" if i % 3 != 2 else f"日本語テスト {i} 한국어",
                f"English subtitle line {i}",
                ["8GB", "香港"],
                i % 3,
                [ov2] if i % 2 == 0 else [ov1, ov3],
                0.06 if i % 4 == 0 else None,
                {"ov_mid": 0.08} if i % 2 == 0 else {"ov_top": 0.10},
            )
            for i in range(20)
        ]

    progress_events: list[float] = []
    tasks_a = _make_tasks(run_a)
    tasks_b = _make_tasks(run_b)
    _execute_render_tasks(tasks_a, 640, 360, opts, lambda p, _m: progress_events.append(p), "測試")
    _execute_render_tasks(tasks_b, 640, 360, opts, None, "測試")

    assert progress_events and progress_events[-1] == 0.30
    for i in range(20):
        pa = run_a / f"frame_{i:03d}.png"
        pb = run_b / f"frame_{i:03d}.png"
        assert pa.exists() and pb.exists()
        with Image.open(pa) as img_a, Image.open(pb) as img_b:
            assert img_a.size == (640, 360)
            assert img_a.getbbox() is not None
            assert img_a.tobytes() == img_b.tobytes(), f"Non-deterministic parallel render at frame {i}"
