"""Tests for Plan A (AI variety-show animated callouts) and Plan B (main subtitle entrance animations & emphasis scaling)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from backend.burn_in import burn_in_hardsubs
from backend.config import resolve_ffmpeg_binaries
from backend.media import probe_media
from backend.models import BurnInOptions, MediaInfo, StyleMode, SubtitleCue, TextOverlay
from backend.renderer import (
    ANIM_DURATION_SEC,
    compute_animation_transform,
    render_subtitle_overlay_image,
)
from backend.variety import (
    AI_VARIETY_ID_PREFIX,
    generate_variety_callouts,
    merge_variety_overlays,
)


def _sample_reel_cues() -> list[SubtitleCue]:
    return [
        SubtitleCue(id="c1", start=0.2, end=1.1, spoken_text="真係頂唔順"),
        SubtitleCue(id="c2", start=1.1, end=2.0, spoken_text="每一次要上廣東話字幕"),
        SubtitleCue(id="c3", start=2.0, end=2.9, spoken_text="CapCut又要收月費"),
        SubtitleCue(id="c4", start=3.0, end=3.9, spoken_text="又要俾簡體字我"),
        SubtitleCue(id="c5", start=4.1, end=5.1, spoken_text="出邊啲網站又要限分鐘"),
        SubtitleCue(id="c6", start=5.2, end=6.0, spoken_text="一係就加浮水印"),
        SubtitleCue(id="c7", start=6.2, end=7.4, spoken_text="整咗一個Mac嘅工具出嚟"),
        SubtitleCue(id="c8", start=7.6, end=9.0, spoken_text="連我部六年舊M1 MacBook Air"),
        SubtitleCue(id="c9", start=9.2, end=10.6, spoken_text="8GB一樣可以離線跑得郁", highlights=["8GB"]),
        SubtitleCue(id="c10", start=10.8, end=12.1, spoken_text="百分之一百免費開源", highlights=["百分之一百", "免費"]),
        SubtitleCue(id="c11", start=12.3, end=13.5, spoken_text="唔使上傳去任何雲端"),
        SubtitleCue(id="c12", start=13.6, end=14.8, spoken_text="下載完即刻用"),
    ]


def test_variety_callout_rules_and_merge_preserves_manual_overlays():
    cues = _sample_reel_cues()
    portrait_info = MediaInfo(duration=15.0, width=1080, height=1920, fps=30.0)
    generated = generate_variety_callouts(
        cues,
        engine="rules",
        source_language="yue",
        media_info=portrait_info,
        max_callouts=5,
    )
    assert 3 <= len(generated) <= 5
    for ov in generated:
        assert ov.id.startswith(AI_VARIETY_ID_PREFIX)
        assert ov.text
        assert ov.animation in ("pop", "slam", "slide")
        assert ov.rotation != 0.0
        assert ov.outer_stroke_width > 0
        assert ov.outer_stroke_color is not None
        assert 0.35 <= ov.pos_x <= 0.65  # Portrait safe center-top zone
        assert 0.14 <= ov.pos_y <= 0.32
        assert ov.end is not None and ov.end > ov.start

    manual = TextOverlay(id="ov_manual_title", text="@henrylin.build", start=0.0, end=None, pos_x=0.2, pos_y=0.1)
    stale_ai = TextOverlay(id="ov_ai_old001", text="舊花字", start=1.0, end=2.5)
    merged = merge_variety_overlays([manual, stale_ai], generated, replace_existing_ai=True)
    assert merged[0].id == "ov_manual_title"
    assert all(ov.id != "ov_ai_old001" for ov in merged)
    assert len(merged) == 1 + len(generated)


def test_variety_callout_local_llm_json_parsing_and_fallback(monkeypatch):
    from backend import variety as var_mod

    class DummyTok:
        def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **_kw):
            return "PROMPT"

    monkeypatch.setattr(var_mod, "get_mlx_llm", lambda _mid: ("mock_m", DummyTok()))
    monkeypatch.setattr(
        var_mod,
        "_generate_text",
        lambda _m, _t, _p, _mt: (
            '<think>select highlights</think>'
            '[{"cue_index": 1, "text": "真係頂唔順！", "mood": "warn", "animation": "slam"},'
            ' {"cue_index": 9, "text": "8GB 照跑得郁！", "mood": "burst", "animation": "pop"},'
            ' {"cue_index": 10, "text": "100% 免費開源", "mood": "info", "animation": "slide"}]'
        ),
    )

    cues = _sample_reel_cues()
    out = generate_variety_callouts(cues, engine="local_llm", llm_model="mock/llm", max_callouts=4)
    assert [ov.text for ov in out] == ["真係頂唔順！", "8GB 照跑得郁！", "100% 免費開源"]
    assert [ov.animation for ov in out] == ["slam", "pop", "slide"]
    assert [ov.variety_preset for ov in out] == ["warn", "burst", "info"]

    # Fallback gracefully with warning when LLM throws OOM
    def _oom(_m, _t, _p, _mt):
        raise RuntimeError("[METAL] Insufficient Memory OutOfMemory")

    monkeypatch.setattr(var_mod, "_generate_text", _oom)
    warns: list[str] = []
    fallback_out = generate_variety_callouts(cues, engine="local_llm", warnings_out=warns)
    assert len(fallback_out) >= 3
    assert len(warns) == 1 and "GPU OOM" in warns[0]


def test_animation_transforms_and_pillow_variety_and_emphasis_scale():
    # Keyframe curves move during entrance and settle cleanly at >= ANIM_DURATION_SEC
    s0, _, _, op0 = compute_animation_transform("pop", 0.02)
    assert s0 < 1.0 and op0 < 1.0
    assert compute_animation_transform("pop", ANIM_DURATION_SEC + 0.05) == (1.0, 0.0, 0.0, 1.0)

    s_slam, _, rot_slam, _ = compute_animation_transform("slam", 0.02)
    assert s_slam > 1.1 and rot_slam < 0.0

    _, dy_slide, _, _ = compute_animation_transform("slide", 0.02)
    assert dy_slide > 0.0

    # Plan B: emphasis_scale=1.25 produces visibly larger foreground ink bbox than 1.0
    opts_base = BurnInOptions(style=StyleMode.SPOKEN, font_size=48, bg_enabled=False, emphasis_scale=1.0)
    opts_boost = BurnInOptions(
        style=StyleMode.SPOKEN,
        font_size=48,
        bg_enabled=False,
        emphasis_scale=1.30,
        subtitle_animation="pop",
    )
    img_base = render_subtitle_overlay_image(640, 360, "8GB一樣跑得郁", "", opts_base, highlights=["8GB"])
    img_boost = render_subtitle_overlay_image(640, 360, "8GB一樣跑得郁", "", opts_boost, highlights=["8GB"])
    img_anim = render_subtitle_overlay_image(
        640, 360, "8GB一樣跑得郁", "", opts_boost, highlights=["8GB"], sub_anim_elapsed=0.02
    )
    b_base = img_base.getbbox()
    b_boost = img_boost.getbbox()
    b_anim = img_anim.getbbox()
    assert b_base and b_boost and b_anim
    assert (b_boost[3] - b_boost[1]) > (b_base[3] - b_base[1])
    assert (b_anim[2] - b_anim[0]) < (b_boost[2] - b_boost[0])  # Early pop frame is scaled down

    # Plan A: double-outlined + tilted + animated variety overlay
    variety_ov = TextOverlay(
        id="ov_ai_test1",
        text="8GB 照跑得郁！",
        start=0.0,
        end=2.0,
        pos_x=0.5,
        pos_y=0.22,
        font_size=64,
        text_color="#FFE135",
        stroke_color="#D91E36",
        stroke_width=6,
        outer_stroke_color="#FFFFFF",
        outer_stroke_width=6,
        rotation=-5.0,
        animation="slam",
        bg_enabled=False,
    )
    ov_static = render_subtitle_overlay_image(640, 360, "", "", opts_base, text_overlays=[variety_ov])
    ov_entry = render_subtitle_overlay_image(
        640, 360, "", "", opts_base, text_overlays=[variety_ov], overlay_anim_elapsed={"ov_ai_test1": 0.02}
    )
    assert ov_static.getbbox() is not None
    assert ov_entry.getbbox() is not None
    assert ov_static.tobytes() != ov_entry.tobytes()


def test_animated_variety_and_emphasis_scale_burn_in_mp4(tmp_path: Path):
    ffmpeg, _ = resolve_ffmpeg_binaries()
    assert ffmpeg

    src_mp4 = tmp_path / "src.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f", "lavfi", "-i", "color=c=0x111827:s=480x270:d=2.0:r=24",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(src_mp4),
        ],
        check=True,
        capture_output=True,
    )
    info = probe_media(src_mp4)
    cues = [
        SubtitleCue(id="v1", start=0.1, end=1.8, spoken_text="8GB一樣可以離線跑得郁", highlights=["8GB"]),
    ]
    overlays = [
        TextOverlay(
            id="ov_ai_burn1",
            text="100% 免費開源！",
            start=0.2,
            end=1.6,
            pos_x=0.5,
            pos_y=0.22,
            font_size=56,
            text_color="#FFE135",
            stroke_color="#D91E36",
            stroke_width=5,
            outer_stroke_color="#FFFFFF",
            outer_stroke_width=5,
            rotation=-4.5,
            animation="slam",
            bg_enabled=False,
        )
    ]
    opts = BurnInOptions(
        style=StyleMode.SPOKEN,
        font_size=42,
        emphasis_enabled=True,
        emphasis_scale=1.25,
        subtitle_animation="pop",
    )
    out_mp4 = tmp_path / "out_variety.mp4"
    burn_in_hardsubs(src_mp4, out_mp4, cues, info, opts, text_overlays=overlays)
    assert out_mp4.exists() and out_mp4.stat().st_size > 2000
    out_info = probe_media(out_mp4)
    assert out_info.has_video and out_info.width == 480 and out_info.height == 270


def test_api_variety_callouts_endpoint(client: TestClient, sample_video: Path):
    with sample_video.open("rb") as f:
        up = client.post("/api/projects/upload", files={"files": ("demo.mp4", f, "video/mp4")})
    assert up.status_code == 200
    pid = up.json()["projects"][0]["id"]

    cues_payload = [c.model_dump(mode="json") for c in _sample_reel_cues()]
    save_res = client.put(f"/api/projects/{pid}/cues", json={"cues": cues_payload, "active_style": "spoken"})
    assert save_res.status_code == 200

    res = client.post(
        f"/api/projects/{pid}/variety-callouts",
        json={"engine": "rules", "max_callouts": 4, "also_highlight_keywords": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "completed"
    assert body["generated_count"] >= 3
    assert len(body["project"]["text_overlays"]) == body["generated_count"]
    assert body["project"]["burn_in_options"]["emphasis_enabled"] is True

    # Security: arbitrary non-allowlisted llm_model must be rejected with HTTP 400
    bad_res = client.post(
        f"/api/projects/{pid}/variety-callouts",
        json={"engine": "local_llm", "llm_model": "/etc/passwd"},
    )
    assert bad_res.status_code == 400


def test_audit_regressions_yuk_guard_overlay_bounds_english_reset_and_long_video_sampling(
    client: TestClient,
    sample_video: Path,
):
    import pytest
    from pydantic import ValidationError

    from backend.glossary import to_hk_traditional
    from backend.variety import _condense_callout_text

    # Genuine 鬱 words in Cantonese-mixed speech must NOT be corrupted to 郁
    assert to_hk_traditional("佢以前抑郁过同抑郁咗好耐") == "佢以前抑鬱過同抑鬱咗好耐"
    assert to_hk_traditional("唔郁闷就一郁闷都冇") == "唔鬱悶就一鬱悶都冇"
    assert to_hk_traditional("部旧机照样跑得郁") == "部舊機照樣跑得郁"

    # TextOverlay must reject inverted end <= start
    with pytest.raises(ValidationError):
        TextOverlay(id="ov_bad", text="bad", start=5.0, end=2.0)

    # Mixed CJK+ASCII condensation must not chop ASCII words mid-word
    condensed = _condense_callout_text("連我部六年舊M1 MacBook Air", is_english=False)
    assert not condensed.endswith("Ma")

    # Importing Cantonese SRT into an English project resets source_language to "yue"
    with sample_video.open("rb") as f:
        up = client.post(
            "/api/projects/upload",
            files={"files": ("en_then_hk.mp4", f, "video/mp4")},
            data={"source_language": "en"},
        )
    assert up.status_code == 200
    pid = up.json()["projects"][0]["id"]
    hk_srt = "1\n00:00:00,000 --> 00:00:01,500\n真係頂唔順香港字幕\n"
    imp = client.post(
        f"/api/projects/{pid}/import-subtitles",
        files={"file": ("hk.srt", hk_srt.encode("utf-8"), "text/plain")},
        data={"style": "auto"},
    )
    assert imp.status_code == 200
    assert imp.json()["project"]["source_language"] == "yue"

    # Long video (>120 cues) stratified sampling must still cover ending cues cleanly
    long_cues = [
        SubtitleCue(id=f"lc_{i}", start=i * 1.5, end=(i + 1) * 1.5, spoken_text=f"第{i}句重點內容8GB免費")
        for i in range(180)
    ]
    out = generate_variety_callouts(long_cues, engine="rules", max_callouts=6)
    assert len(out) >= 4
    assert max(ov.start for ov in out) > 120.0
