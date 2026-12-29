"""Long-video (60-minute / 800-cue / 4,800-word) stress & latency regression test suite for HKSRT."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.models import (
    BurnInOptions,
    JobStatus,
    MediaInfo,
    Project,
    StyleMode,
    SubtitleCue,
    TextOverlay,
    WordTiming,
)
from backend.storage import (
    create_cues_backup,
    list_cues_backups,
    list_project_summaries,
    load_project,
    restore_cues_backup,
    save_project,
)

LONG_VIDEO_DURATION_SEC = 3600.0  # 60 minutes
LONG_VIDEO_CUE_COUNT = 800
WORDS_PER_CUE = 6  # 800 * 6 = 4,800 word-level timestamps

_SPOKEN_TEMPLATES: tuple[str, ...] = (
    "佢地今日喺旺角茶餐廳食野講緊香港剪片心得",
    "唔系講笑部舊M1 MacBook Air 8GB一樣跑得郁",
    "搭的土去銅鑼灣拍片真係頂唔順又塞車",
    "百分之一百免費開源唔使上傳去任何雲端好放心",
    "我哋用緊本地AI模型自動幫條長片校對廣東話字幕",
    "呢個實測跑足六十分鐘睇下時間軸同匯出快唔快",
    "原來剪長片最怕字幕清單一捲動就卡住或者閃退",
    "下載完即刻用零浮水印仲支援中英雙語同綜藝花字",
)

_WRITTEN_TEMPLATES: tuple[str, ...] = (
    "他們今天在旺角茶餐廳吃東西談論香港剪輯心得",
    "不是開玩笑舊款M1 MacBook Air 8GB一樣能順暢運行",
    "乘搭的士到銅鑼灣拍片實在受不了又遇到塞車",
    "百分之一百免費開源毋須上傳至任何雲端非常安心",
    "我們使用本地AI模型自動為長片校對廣東話字幕",
    "這項實測運行足六十分鐘測試時間軸及匯出速度",
    "原來剪輯長片最擔心字幕清單捲動時卡頓或閃退",
    "下載後即可使用零浮水印更支援中英雙語與綜藝花字",
)

_ENGLISH_TEMPLATES: tuple[str, ...] = (
    "they dont know how fast local hong kong subtitles run",
    "even an 8GB M1 MacBook Air handles long videos smoothly",
    "taking a taxi to Causeway Bay during rush hour is wild",
    "one hundred percent free and offline with zero cloud uploads",
    "we use local MLX models to proofread Cantonese dialogue",
    "this sixty minute stress test checks export and timeline speed",
    "editing long videos needs smooth virtual scrolling without lag",
    "download and start immediately with bilingual and variety styles",
)

_WORD_TOKENS: tuple[tuple[str, ...], ...] = (
    ("佢地", "今日", "喺旺角", "茶餐廳", "食野", "講心得"),
    ("唔系", "講笑", "8GB", "一樣", "跑得", "好順暢"),
    ("搭的土", "去銅鑼灣", "拍片", "真係", "頂唔順", "塞車"),
    ("百分百", "免費", "開源", "唔使", "上傳", "雲端"),
    ("我哋", "用緊", "本地AI", "自動", "校對", "字幕"),
    ("呢個", "實測", "跑足", "六十分鐘", "睇下", "速度"),
    ("原來", "剪長片", "最怕", "捲動", "卡住", "閃退"),
    ("下載完", "即刻用", "零浮水印", "支援", "雙語", "花字"),
)


def _build_60min_cues(cue_count: int = LONG_VIDEO_CUE_COUNT) -> list[SubtitleCue]:
    """Generate `cue_count` realistic bilingual cues across 60 minutes with 6 word timings each."""
    step = LONG_VIDEO_DURATION_SEC / cue_count  # 4.5s per cue slot
    cues: list[SubtitleCue] = []
    for i in range(cue_count):
        t_idx = i % len(_SPOKEN_TEMPLATES)
        start = round(i * step + 0.15, 3)
        end = round(min(LONG_VIDEO_DURATION_SEC, start + step - 0.35), 3)
        word_dur = (end - start) / WORDS_PER_CUE
        tokens = _WORD_TOKENS[t_idx]
        words = [
            WordTiming(
                word=tokens[w],
                start=round(start + w * word_dur, 3),
                end=round(start + (w + 1) * word_dur, 3),
            )
            for w in range(WORDS_PER_CUE)
        ]
        highlights = ["8GB", "免費"] if i % 4 == 1 else (["香港"] if i % 4 == 0 else [])
        cues.append(
            SubtitleCue(
                id=f"cue_{i + 1:04d}",
                start=start,
                end=end,
                spoken_text=f"{_SPOKEN_TEMPLATES[t_idx]} ({i + 1})",
                written_text=f"{_WRITTEN_TEMPLATES[t_idx]} ({i + 1})",
                english_text=f"{_ENGLISH_TEMPLATES[t_idx]} #{i + 1}",
                translated_text=f"日本語テスト字幕 {i + 1}",
                raw_text=_SPOKEN_TEMPLATES[t_idx],
                highlights=highlights,
                words=words,
            )
        )
    return cues


def _build_variety_overlays() -> list[TextOverlay]:
    return [
        TextOverlay(
            id="ov_manual_brand",
            text="@hksrt.studio · 60min 實測",
            start=0.0,
            end=None,
            pos_x=0.18,
            pos_y=0.09,
            font_size=36,
            bg_enabled=True,
            bg_opacity=0.65,
        ),
        TextOverlay(
            id="ov_ai_hook01",
            text="真係頂唔順！",
            start=10.0,
            end=13.0,
            pos_x=0.50,
            pos_y=0.18,
            font_size=72,
            text_color="#FFE135",
            stroke_color="#D91E36",
            stroke_width=6,
            outer_stroke_color="#FFFFFF",
            outer_stroke_width=6,
            rotation=-4.5,
            animation="slam",
            variety_preset="burst",
            bg_enabled=False,
        ),
        TextOverlay(
            id="ov_ai_mid002",
            text="8GB 照跑得郁！",
            start=900.0,
            end=903.0,
            pos_x=0.28,
            pos_y=0.23,
            font_size=70,
            text_color="#FFFFFF",
            stroke_color="#1D4ED8",
            stroke_width=6,
            outer_stroke_color="#38BDF8",
            outer_stroke_width=5,
            rotation=4.0,
            animation="pop",
            variety_preset="punchline",
            bg_enabled=False,
        ),
        TextOverlay(
            id="ov_ai_mid003",
            text="100% 免費離線",
            start=1800.0,
            end=1803.0,
            pos_x=0.72,
            pos_y=0.21,
            font_size=62,
            text_color="#FFFFFF",
            stroke_color="#0F172A",
            stroke_width=4,
            outer_stroke_color="#FACC15",
            outer_stroke_width=4,
            rotation=-3.5,
            animation="slide",
            variety_preset="info",
            bg_enabled=True,
            bg_color="#0F172A",
            bg_opacity=0.84,
        ),
        TextOverlay(
            id="ov_ai_late04",
            text="60 分鐘零卡頓！",
            start=2700.0,
            end=2703.0,
            pos_x=0.32,
            pos_y=0.18,
            font_size=72,
            text_color="#FFE135",
            stroke_color="#D91E36",
            stroke_width=6,
            outer_stroke_color="#FFFFFF",
            outer_stroke_width=6,
            rotation=5.0,
            animation="slam",
            variety_preset="burst",
            bg_enabled=False,
        ),
        TextOverlay(
            id="ov_ai_end005",
            text="下載即刻用！",
            start=3580.0,
            end=3583.0,
            pos_x=0.68,
            pos_y=0.24,
            font_size=70,
            text_color="#FFFFFF",
            stroke_color="#991B1B",
            stroke_width=6,
            outer_stroke_color="#FACC15",
            outer_stroke_width=5,
            rotation=-4.0,
            animation="pop",
            variety_preset="warn",
            bg_enabled=False,
        ),
    ]


def _seed_long_video_project(project_id: str = "stress_60min_800cues") -> Project:
    cues = _build_60min_cues(LONG_VIDEO_CUE_COUNT)
    overlays = _build_variety_overlays()
    proj = Project(
        id=project_id,
        name="香港長片60分鐘壓力測試",
        original_filename="hk_podcast_60min.mp4",
        media_path="/tmp/hk_podcast_60min.mp4",
        asr_model="mlx-community/Qwen3-ASR-1.7B-8bit",
        source_language="yue",
        target_style="all",
        active_style=StyleMode.SPOKEN_EN,
        status=JobStatus.COMPLETED,
        progress=1.0,
        stage_message="已完成 800 句長片壓力測試準備",
        media_info=MediaInfo(
            duration=LONG_VIDEO_DURATION_SEC,
            width=1920,
            height=1080,
            fps=30.0,
            has_video=True,
            has_audio=True,
            file_size=2_400_000_000,
        ),
        cues=cues,
        text_overlays=overlays,
        translated_language="日本語",
        burn_in_options=BurnInOptions(
            style=StyleMode.SPOKEN_EN,
            font_size=52,
            emphasis_enabled=True,
            emphasis_scale=1.25,
            karaoke_mode="pill",
            subtitle_animation="pop",
        ),
    )
    return save_project(proj)


def test_long_video_storage_atomic_save_load_summary_and_backup(isolated_data_dir: Path):
    """60-min / 800-cue / 4,800-word atomic save, load, summary, and backup round-trip."""
    cues = _build_60min_cues(LONG_VIDEO_CUE_COUNT)
    total_words = sum(len(c.words) for c in cues)
    assert len(cues) == LONG_VIDEO_CUE_COUNT
    assert total_words == LONG_VIDEO_CUE_COUNT * WORDS_PER_CUE == 4800

    proj = Project(
        id="stress_storage_800",
        name="長片儲存測試",
        original_filename="long_60min.mp4",
        media_path=str(isolated_data_dir / "long_60min.mp4"),
        asr_model="mlx-community/Qwen3-ASR-1.7B-8bit",
        status=JobStatus.COMPLETED,
        active_style=StyleMode.SPOKEN_EN,
        media_info=MediaInfo(duration=LONG_VIDEO_DURATION_SEC, width=1920, height=1080, fps=30.0),
        cues=cues,
        text_overlays=_build_variety_overlays(),
        translated_language="日本語",
    )

    t0 = time.perf_counter()
    save_project(proj)
    save_s = time.perf_counter() - t0
    assert save_s < 2.0, f"Atomic save of 800 cues / 4,800 words too slow: {save_s:.3f}s"

    t0 = time.perf_counter()
    loaded = load_project(proj.id)
    load_s = time.perf_counter() - t0
    assert loaded is not None
    assert len(loaded.cues) == LONG_VIDEO_CUE_COUNT
    assert sum(len(c.words) for c in loaded.cues) == 4800
    assert len(loaded.text_overlays) == 6
    assert loaded.cues[0].start == cues[0].start
    assert loaded.cues[-1].end == cues[-1].end
    assert load_s < 2.0, f"Atomic load of 800 cues / 4,800 words too slow: {load_s:.3f}s"

    t0 = time.perf_counter()
    summaries = list_project_summaries()
    summary_s = time.perf_counter() - t0
    assert len(summaries) == 1
    assert summaries[0]["cue_count"] == LONG_VIDEO_CUE_COUNT
    assert "cues" not in summaries[0]
    assert summary_s < 0.5, f"Lightweight project summary too slow: {summary_s:.3f}s"

    t0 = time.perf_counter()
    bak = create_cues_backup(loaded, reason="長片壓測備份")
    assert bak is not None
    assert len(list_cues_backups(proj.id)) == 1
    restored = restore_cues_backup(proj.id, bak["id"])
    backup_rt_s = time.perf_counter() - t0
    assert restored is not None
    assert len(restored.cues) == LONG_VIDEO_CUE_COUNT
    assert sum(len(c.words) for c in restored.cues) == 4800
    assert backup_rt_s < 3.0, f"Backup + restore of 800 cues too slow: {backup_rt_s:.3f}s"


def test_long_video_api_put_cues_800_cues(client: TestClient):
    """PUT /api/projects/{id}/cues with 800 bilingual cues + 4,800 word timings."""
    proj = _seed_long_video_project("stress_put_cues")
    payload_cues = [c.model_dump(mode="json") for c in proj.cues]
    # Deliberately swap two cues to verify server-side deterministic sorting
    payload_cues[10], payload_cues[11] = payload_cues[11], payload_cues[10]

    t0 = time.perf_counter()
    res = client.put(
        f"/api/projects/{proj.id}/cues",
        json={"cues": payload_cues, "active_style": "spoken_en"},
    )
    elapsed_s = time.perf_counter() - t0

    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["cues"]) == LONG_VIDEO_CUE_COUNT
    assert body["cues"][10]["id"] == "cue_0011"
    assert body["cues"][11]["id"] == "cue_0012"
    assert sum(len(c["words"]) for c in body["cues"]) == 4800
    assert elapsed_s < 3.0, f"PUT /cues (800 cues / 4,800 words) too slow: {elapsed_s:.3f}s"


def test_long_video_api_all_5_exports_and_srt_reimport_roundtrip(client: TestClient):
    """Export all 5 formats (srt, vtt, ass, txt, json) for 800 cues + .srt re-import round-trip."""
    proj = _seed_long_video_project("stress_exports")

    # 1. SRT export
    t0 = time.perf_counter()
    r_srt = client.get(f"/api/projects/{proj.id}/export?fmt=srt&style=spoken_en")
    srt_s = time.perf_counter() - t0
    assert r_srt.status_code == 200
    srt_text = r_srt.content.decode("utf-8-sig")
    assert f"\n{LONG_VIDEO_CUE_COUNT}\n" in srt_text
    assert "00:59:" in srt_text
    assert srt_s < 2.0, f"SRT export too slow: {srt_s:.3f}s"

    # 2. VTT export
    t0 = time.perf_counter()
    r_vtt = client.get(f"/api/projects/{proj.id}/export?fmt=vtt&style=bilingual")
    vtt_s = time.perf_counter() - t0
    assert r_vtt.status_code == 200
    assert r_vtt.text.startswith("WEBVTT")
    assert r_vtt.text.count(" --> ") == LONG_VIDEO_CUE_COUNT
    assert vtt_s < 2.0, f"VTT export too slow: {vtt_s:.3f}s"

    # 3. ASS export
    t0 = time.perf_counter()
    r_ass = client.get(f"/api/projects/{proj.id}/export?fmt=ass&style=spoken_en")
    ass_s = time.perf_counter() - t0
    assert r_ass.status_code == 200
    assert r_ass.text.count("\nDialogue: ") == LONG_VIDEO_CUE_COUNT
    assert ass_s < 2.0, f"ASS export too slow: {ass_s:.3f}s"

    # 4. TXT export
    t0 = time.perf_counter()
    r_txt = client.get(f"/api/projects/{proj.id}/export?fmt=txt&style=spoken")
    txt_s = time.perf_counter() - t0
    assert r_txt.status_code == 200
    assert len([ln for ln in r_txt.text.splitlines() if ln.strip()]) == LONG_VIDEO_CUE_COUNT
    assert txt_s < 2.0, f"TXT export too slow: {txt_s:.3f}s"

    # 5. JSON export
    t0 = time.perf_counter()
    r_json = client.get(f"/api/projects/{proj.id}/export?fmt=json&style=spoken_en")
    json_s = time.perf_counter() - t0
    assert r_json.status_code == 200
    parsed_json = json.loads(r_json.text)
    assert len(parsed_json) == LONG_VIDEO_CUE_COUNT
    assert sum(len(c["words"]) for c in parsed_json) == 4800
    assert json_s < 2.5, f"JSON export too slow: {json_s:.3f}s"

    # 6. .SRT re-import round-trip (bilingual spoken + English)
    t0 = time.perf_counter()
    r_imp = client.post(
        f"/api/projects/{proj.id}/import-subtitles",
        files={"file": ("roundtrip_60min.srt", r_srt.content, "application/x-subrip")},
        data={"style": "auto"},
    )
    imp_s = time.perf_counter() - t0
    assert r_imp.status_code == 200, r_imp.text
    imp_body = r_imp.json()
    assert imp_body["imported_count"] == LONG_VIDEO_CUE_COUNT
    assert imp_body["detected_style"] == "spoken_en"
    reimported = imp_body["project"]["cues"]
    assert abs(reimported[0]["start"] - proj.cues[0].start) < 0.01
    assert abs(reimported[-1]["end"] - proj.cues[-1].end) < 0.01
    assert reimported[0]["spoken_text"] == proj.cues[0].spoken_text
    assert reimported[0]["english_text"] == proj.cues[0].english_text
    assert imp_s < 3.0, f"SRT re-import round-trip (800 cues) too slow: {imp_s:.3f}s"


def test_long_video_api_glossary_and_find_replace_800_cues(client: TestClient):
    """apply-glossary and find-replace across 800 bilingual cues."""
    proj = _seed_long_video_project("stress_glossary_fr")

    t0 = time.perf_counter()
    r_gl = client.post(f"/api/projects/{proj.id}/apply-glossary")
    gl_s = time.perf_counter() - t0
    assert r_gl.status_code == 200, r_gl.text
    gl_cues = r_gl.json()["cues"]
    assert len(gl_cues) == LONG_VIDEO_CUE_COUNT
    assert "佢哋" in gl_cues[0]["spoken_text"] and "食嘢" in gl_cues[0]["spoken_text"]
    assert "唔係" in gl_cues[1]["spoken_text"]
    assert "的士" in gl_cues[2]["spoken_text"]
    assert gl_s < 3.0, f"apply-glossary on 800 cues too slow: {gl_s:.3f}s"

    # "旺角" appears in spoken_text & written_text of 100 cues (every 8th cue -> 200 total matches)
    t0 = time.perf_counter()
    r_fr = client.post(
        f"/api/projects/{proj.id}/find-replace",
        json={"find_text": "旺角", "replace_text": "尖沙咀", "target_field": "all"},
    )
    fr_s = time.perf_counter() - t0
    assert r_fr.status_code == 200, r_fr.text
    fr_body = r_fr.json()
    assert fr_body["replaced_count"] == 200
    assert "尖沙咀" in fr_body["project"]["cues"][0]["spoken_text"]
    assert "尖沙咀" in fr_body["project"]["cues"][0]["written_text"]
    assert fr_s < 2.0, f"find-replace on 800 cues too slow: {fr_s:.3f}s"


def test_long_video_api_rule_based_proofread_800_cues(client: TestClient):
    """Rule-based proofread across spoken, written, and English tracks on 800 cues."""
    proj = _seed_long_video_project("stress_proofread")

    t0 = time.perf_counter()
    res = client.post(
        f"/api/projects/{proj.id}/proofread",
        json={"engine": "rules", "target_field": "all"},
    )
    elapsed_s = time.perf_counter() - t0

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "completed"
    assert body["changes_count"] >= 300
    cues = body["project"]["cues"]
    assert "佢哋" in cues[0]["spoken_text"]
    assert "don't" in cues[0]["english_text"]
    assert "Hong Kong" in cues[0]["english_text"]
    assert elapsed_s < 5.0, f"Rule-based proofread on 800 cues (all 3 tracks) too slow: {elapsed_s:.3f}s"


def test_long_video_api_rule_based_variety_callouts_800_cues(client: TestClient):
    """Rule-based variety-callouts + auto-highlights on 800 cues."""
    proj = _seed_long_video_project("stress_variety")

    t0 = time.perf_counter()
    res = client.post(
        f"/api/projects/{proj.id}/variety-callouts",
        json={
            "engine": "rules",
            "target_field": "spoken_text",
            "max_callouts": 6,
            "replace_existing_ai": True,
            "also_highlight_keywords": True,
        },
    )
    elapsed_s = time.perf_counter() - t0

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "completed"
    assert 3 <= body["generated_count"] <= 6
    assert body["highlighted_count"] > 0
    overlays = body["project"]["text_overlays"]
    # Manual watermark overlay must be preserved alongside newly generated AI callouts
    assert any(o["id"] == "ov_manual_brand" for o in overlays)
    ai_overlays = [o for o in overlays if o["id"].startswith("ov_ai_")]
    assert len(ai_overlays) == body["generated_count"]
    assert elapsed_s < 3.0, f"Rule-based variety-callouts on 800 cues too slow: {elapsed_s:.3f}s"


def test_long_video_api_subtitle_preview_png_render(client: TestClient):
    """Pixel-exact Pillow subtitle-preview PNG render with bilingual text, highlights, karaoke, and variety overlays."""
    proj = _seed_long_video_project("stress_preview_png")

    t0 = time.perf_counter()
    res = client.post(
        f"/api/projects/{proj.id}/subtitle-preview",
        json={
            "primary_text": "唔係講笑部舊M1 MacBook Air 8GB一樣跑得郁",
            "secondary_text": "Even an 8GB M1 MacBook Air handles long videos smoothly",
            "highlights": ["8GB", "M1"],
            "active_word_index": 2,
            "text_overlays": [ov.model_dump(mode="json") for ov in proj.text_overlays],
            "options": proj.burn_in_options.model_dump(mode="json"),
        },
    )
    elapsed_s = time.perf_counter() - t0

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "image/png"
    assert res.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(res.content) > 1024
    assert elapsed_s < 2.0, f"subtitle-preview PNG render too slow: {elapsed_s:.3f}s"
