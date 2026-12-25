"""API tests for projects, cues, glossary, proofreading, streaming, overlays, and architecture invariants."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.models import BurnInOptions, JobStatus, MediaInfo, Project, SubtitleCue, TextOverlay


def test_api_upload_cues_glossary_proofread_convert_and_find_replace(
    client: TestClient, sample_video: Path, upload_sample_project
):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/models").status_code == 200

    # Default upload must NOT auto-start transcription
    with sample_video.open("rb") as f:
        default_up = client.post(
            "/api/projects/upload",
            files=[("files", ("manual_wait.mp4", f, "video/mp4"))],
        )
    assert default_up.status_code == 200
    idle_proj = default_up.json()["projects"][0]
    assert idle_proj["status"] == "completed"
    assert idle_proj["cues"] == []
    assert client.delete(f"/api/projects/{idle_proj['id']}").status_code == 200

    pid = upload_sample_project("香港測試.mp4")

    # Update cues
    upd = client.put(
        f"/api/projects/{pid}/cues",
        json={
            "active_style": "spoken",
            "cues": [
                {
                    "id": "cue_1",
                    "start": 0.1,
                    "end": 1.8,
                    "spoken_text": "佢地唔系喺旺角食野",
                    "written_text": "",
                }
            ],
        },
    )
    assert upd.status_code == 200

    # Built-in HK glossary fixes
    gl_res = client.post(f"/api/projects/{pid}/apply-glossary")
    assert gl_res.status_code == 200
    fixed_text = gl_res.json()["cues"][0]["spoken_text"]
    assert "佢哋" in fixed_text and "唔係" in fixed_text and "食嘢" in fixed_text

    # Cantonese & English proofreading
    pr_res = client.post(
        f"/api/projects/{pid}/proofread",
        json={"engine": "rules", "target_field": "spoken_text"},
    )
    assert pr_res.status_code == 200
    assert pr_res.json()["status"] == "completed"

    client.put(
        f"/api/projects/{pid}/cues",
        json={
            "active_style": "spoken_en",
            "cues": [
                {
                    "id": "cue_1",
                    "start": 0.1,
                    "end": 1.8,
                    "spoken_text": "佢哋唔係喺旺角食嘢",
                    "written_text": "",
                    "english_text": "they dont eat in hong kong",
                }
            ],
        },
    )
    pr_en = client.post(
        f"/api/projects/{pid}/proofread",
        json={"engine": "rules", "target_field": "english_text"},
    )
    assert pr_en.status_code == 200
    assert pr_en.json()["project"]["cues"][0]["english_text"] == "They don't eat in Hong Kong"

    srt_en_res = client.get(f"/api/projects/{pid}/export?fmt=srt&style=spoken_en")
    assert srt_en_res.status_code == 200
    assert "They don't eat in Hong Kong" in srt_en_res.text

    # Convert spoken -> written via rules
    conv_res = client.post(
        f"/api/projects/{pid}/convert",
        json={"direction": "spoken_to_written", "engine": "rules"},
    )
    assert conv_res.status_code == 200
    written_text = conv_res.json()["project"]["cues"][0]["written_text"]
    assert "他們" in written_text and "不是" in written_text

    # Find & replace + bilingual export
    fr_res = client.post(
        f"/api/projects/{pid}/find-replace",
        json={"find_text": "旺角", "replace_text": "銅鑼灣", "target_field": "both"},
    )
    assert fr_res.status_code == 200
    assert fr_res.json()["replaced_count"] == 2

    srt_res = client.get(f"/api/projects/{pid}/export?fmt=srt&style=bilingual")
    assert srt_res.status_code == 200
    assert "銅鑼灣" in srt_res.text

    # Delete project
    assert client.delete(f"/api/projects/{pid}").status_code == 200


def test_api_media_and_preview_audio_range_streaming(client: TestClient, upload_sample_project):
    pid = upload_sample_project("stream_test.mp4")

    range_res = client.get(f"/api/projects/{pid}/media", headers={"Range": "bytes=0-1023"})
    assert range_res.status_code == 206
    assert len(range_res.content) == 1024

    audio_res = client.get(f"/api/projects/{pid}/audio", headers={"Range": "bytes=0-1023"})
    assert audio_res.status_code == 206
    assert audio_res.headers["content-type"].startswith("audio/wav")
    assert len(audio_res.content) == 1024


def test_api_reference_script_and_srt_vtt_import(client: TestClient, upload_sample_project):
    pid = upload_sample_project("import_test.mp4")

    # Reference script persistence
    ref_res = client.put(
        f"/api/projects/{pid}/reference-script",
        json={"reference_script": "Anta, Xtep, Bain, Jaecoo, constant currency"},
    )
    assert ref_res.status_code == 200
    assert "Jaecoo" in ref_res.json()["reference_script"]
    assert client.get(f"/api/projects/{pid}").json()["reference_script"] == "Anta, Xtep, Bain, Jaecoo, constant currency"

    # Import valid WebVTT
    vtt_payload = (
        b"WEBVTT\n\n"
        b"00:00.100 --> 00:01.200\n"
        b"Hello from imported VTT\n\n"
        b"00:01.300 --> 00:02.000\n"
        b"second line continues cleanly\n"
    )
    imp_res = client.post(
        f"/api/projects/{pid}/import-subtitles",
        files={"file": ("demo.vtt", vtt_payload, "text/vtt")},
        data={"style": "auto"},
    )
    assert imp_res.status_code == 200
    imp_data = imp_res.json()
    assert imp_data["imported_count"] == 2
    assert imp_data["detected_style"] == "english"
    assert imp_data["project"]["cues"][0]["english_text"] == "Hello from imported VTT"

    # Reject invalid subtitle file extension
    bad_imp = client.post(
        f"/api/projects/{pid}/import-subtitles",
        files={"file": ("notes.txt", b"not a subtitle", "text/plain")},
    )
    assert bad_imp.status_code == 400


def test_api_burn_options_preview_png_auto_highlight_and_extra_text_overlays(
    client: TestClient, upload_sample_project
):
    pid = upload_sample_project("preview_test.mp4")

    # Burn options persistence
    opt_res = client.put(
        f"/api/projects/{pid}/burn-options",
        json={"style": "spoken", "pos_x": 0.35, "pos_y": 0.25, "font_size": 64, "stroke_width": 4},
    )
    assert opt_res.status_code == 200
    assert opt_res.json()["pos_x"] == 0.35
    assert opt_res.json()["pos_y"] == 0.25

    # Pixel-exact PNG preview
    prev_res = client.post(
        f"/api/projects/{pid}/subtitle-preview",
        json={
            "primary_text": "歡迎來到香港",
            "secondary_text": "",
            "options": {"style": "spoken", "pos_x": 0.35, "pos_y": 0.25, "font_size": 64},
        },
    )
    assert prev_res.status_code == 200
    assert prev_res.headers["content-type"] == "image/png"
    assert prev_res.content[:8] == b"\x89PNG\r\n\x1a\n"

    # Auto-highlight + karaoke/emphasis/drop-shadow PNG preview
    client.put(
        f"/api/projects/{pid}/cues",
        json={
            "active_style": "english",
            "cues": [
                {"id": "c1", "start": 0.1, "end": 1.8, "english_text": "Nike sales dropped 17% fast"}
            ],
        },
    )
    hl_res = client.post(
        f"/api/projects/{pid}/auto-highlight",
        json={"engine": "rules", "target_field": "english_text", "max_per_cue": 2},
    )
    assert hl_res.status_code == 200
    assert hl_res.json()["status"] == "completed"

    karaoke_prev = client.post(
        f"/api/projects/{pid}/subtitle-preview",
        json={
            "primary_text": "Nike sales dropped 17% fast",
            "secondary_text": "",
            "highlights": ["17%", "dropped"],
            "active_word_index": 2,
            "options": {
                "style": "english",
                "font_size": 52,
                "bg_enabled": False,
                "bg_opacity": 0.0,
                "shadow_enabled": True,
                "shadow_opacity": 0.85,
                "shadow_blur": 8,
                "emphasis_enabled": True,
                "emphasis_color": "#FACC15",
                "karaoke_mode": "pill",
                "karaoke_color": "#FDE047",
                "karaoke_text_color": "#111827",
            },
        },
    )
    assert karaoke_prev.status_code == 200
    assert len(karaoke_prev.content) > 500

    # Extra text overlays PUT + preview
    ov_top = TextOverlay(id="ov_top", text="Nike 財報重點", pos_x=0.5, pos_y=0.14, font_size=64)
    ov_corner = TextOverlay(id="ov_corner", text="@HKSRTStudio", start=0.5, end=1.5, pos_x=0.2, pos_y=0.1)
    put_ov = client.put(
        f"/api/projects/{pid}/text-overlays",
        json={"text_overlays": [ov_top.model_dump(), ov_corner.model_dump()]},
    )
    assert put_ov.status_code == 200
    assert len(put_ov.json()) == 2
    assert len(client.get(f"/api/projects/{pid}").json()["text_overlays"]) == 2

    ov_prev = client.post(
        f"/api/projects/{pid}/subtitle-preview",
        json={
            "primary_text": "底部主字幕",
            "secondary_text": "",
            "text_overlays": [ov_top.model_dump(), ov_corner.model_dump()],
            "options": {"style": "spoken", "font_size": 48},
        },
    )
    assert ov_prev.status_code == 200
    assert len(ov_prev.content) > 500

    # Enforce MAX_TEXT_OVERLAYS=30 limit cleanly
    from backend.models import MAX_TEXT_OVERLAYS

    max_list = [TextOverlay(id=f"ov_{i}", text=f"文字 {i}", start=float(i % 5), end=float((i % 5) + 1)).model_dump() for i in range(MAX_TEXT_OVERLAYS)]
    assert client.put(f"/api/projects/{pid}/text-overlays", json={"text_overlays": max_list}).status_code == 200

    over_list = [*max_list, TextOverlay(id="ov_overflow", text="超出上限").model_dump()]
    assert client.put(f"/api/projects/{pid}/text-overlays", json={"text_overlays": over_list}).status_code == 422


def test_api_font_cache_hex_validation_model_allowlist_and_health_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    import backend.audio as audio_mod
    import backend.config as cfg
    import backend.main as main_mod

    # 1. Cached font discovery & _load_hk_font memoization
    cfg.discover_hk_fonts.cache_clear()
    f1 = cfg.discover_hk_fonts()
    f2 = cfg.discover_hk_fonts()
    assert f1 == f2
    assert cfg.discover_hk_fonts.cache_info().hits >= 1

    audio_mod._load_hk_font.cache_clear()
    font_a = audio_mod._load_hk_font(None, 48, text="香港廣東話字幕")
    font_b = audio_mod._load_hk_font(None, 48, text="另一句廣東話字幕")
    assert font_a is font_b
    assert audio_mod._load_hk_font.cache_info().hits >= 1

    # 2. Hex color validation on BurnInOptions & TextOverlay
    ok_opts = BurnInOptions(text_color="#FFF", karaoke_color="#fde047")
    assert ok_opts.text_color == "#FFF"
    with pytest.raises(ValidationError):
        BurnInOptions(karaoke_color="red; background:url(x)")
    with pytest.raises(ValidationError):
        TextOverlay(id="bad", text="hi", text_color="javascript:alert(1)")

    # 3. Model download allowlist & in-flight deduplication
    started_evt = threading.Event()
    release_evt = threading.Event()
    calls: list[str] = []

    def fake_download(repo_id: str):
        calls.append(repo_id)
        started_evt.set()
        release_evt.wait(timeout=3.0)

    monkeypatch.setattr(main_mod, "download_hf_model", fake_download)
    valid_repo = cfg.ASR_MODELS[0]["id"]

    bad = client.post("/api/models/download", params={"repo_id": "untrusted/evil-repo"})
    assert bad.status_code == 400

    r1 = client.post("/api/models/download", params={"repo_id": valid_repo})
    assert r1.status_code == 200 and r1.json()["status"] == "started"
    assert started_evt.wait(timeout=2.0)

    r2 = client.post("/api/models/download", params={"repo_id": valid_repo})
    assert r2.status_code == 200 and r2.json()["status"] == "already_downloading"

    # 4. /api/health exposes canonical shared metadata
    h = client.get("/api/health").json()
    assert len(h["style_meta"]) == 8
    assert len(h["translation_languages"]) >= 15
    assert any(lang["code"] == "ja" for lang in h["translation_languages"])
    assert len(h["resolution_presets"]) == 6

    release_evt.set()
    assert calls == [valid_repo]


def test_backend_decomposition_routes_and_lightweight_summaries(client: TestClient):
    """Verify router decomposition preserves all 43 routes and list_project_summaries stays lightweight."""
    import backend.storage as st
    from backend.asr import list_models_with_status as asr_list
    from backend.asr import segments_to_cues as asr_build
    from backend.audio import burn_in_hardsubs as audio_bi_fn
    from backend.audio import probe_media as audio_probe
    from backend.audio import render_subtitle_overlay_bytes as audio_ren_bytes
    from backend.burn_in import burn_in_hardsubs as bi_fn
    from backend.events import EventHub as ev_hub
    from backend.main import app
    from backend.media import probe_media as media_probe
    from backend.model_registry import list_models_with_status as reg_list
    from backend.queue_manager import EventHub as qm_hub
    from backend.renderer import render_subtitle_overlay_bytes as ren_bytes
    from backend.segmentation import segments_to_cues as seg_build

    assert media_probe is audio_probe
    assert ren_bytes is audio_ren_bytes
    assert bi_fn is audio_bi_fn
    assert reg_list is asr_list
    assert seg_build is asr_build
    assert ev_hub is qm_hub

    openapi_paths = app.openapi()["paths"]
    registered = {
        (method.upper(), path)
        for path, ops in openapi_paths.items()
        for method in ops.keys()
    }
    expected_routes = {
        ("GET", "/"),
        ("GET", "/api/health"),
        ("GET", "/api/models"),
        ("POST", "/api/models/download"),
        ("GET", "/api/settings"),
        ("PUT", "/api/settings"),
        ("GET", "/api/glossary"),
        ("PUT", "/api/glossary"),
        ("GET", "/api/events"),
        ("GET", "/api/projects"),
        ("POST", "/api/projects/upload"),
        ("GET", "/api/projects/{project_id}"),
        ("DELETE", "/api/projects/{project_id}"),
        ("POST", "/api/projects/{project_id}/transcribe"),
        ("POST", "/api/projects/{project_id}/cancel"),
        ("GET", "/api/projects/{project_id}/waveform"),
        ("GET", "/api/projects/{project_id}/media"),
        ("GET", "/api/projects/{project_id}/audio"),
        ("GET", "/api/projects/{project_id}/backups"),
        ("POST", "/api/projects/{project_id}/backups/{backup_id}/restore"),
        ("PUT", "/api/projects/{project_id}/cues"),
        ("POST", "/api/projects/{project_id}/import-subtitles"),
        ("POST", "/api/projects/{project_id}/apply-glossary"),
        ("POST", "/api/projects/{project_id}/find-replace"),
        ("PUT", "/api/projects/{project_id}/reference-script"),
        ("POST", "/api/projects/{project_id}/proofread"),
        ("POST", "/api/projects/{project_id}/convert"),
        ("POST", "/api/projects/{project_id}/translate"),
        ("POST", "/api/projects/{project_id}/auto-highlight"),
        ("GET", "/api/projects/{project_id}/export"),
        ("GET", "/api/style-presets"),
        ("POST", "/api/style-presets"),
        ("PUT", "/api/style-presets/{preset_id}"),
        ("DELETE", "/api/style-presets/{preset_id}"),
        ("PUT", "/api/projects/{project_id}/text-overlays"),
        ("PUT", "/api/projects/{project_id}/burn-options"),
        ("POST", "/api/projects/{project_id}/subtitle-preview"),
        ("POST", "/api/projects/{project_id}/burn-in"),
        ("GET", "/api/burn-jobs"),
        ("DELETE", "/api/burn-jobs/completed"),
        ("POST", "/api/burn-jobs/{job_id}/cancel"),
        ("GET", "/api/projects/{project_id}/hardsubs/{filename}"),
        ("DELETE", "/api/projects/{project_id}/hardsubs/{filename}"),
    }
    missing = expected_routes - registered
    assert not missing, f"Missing routes after router split: {missing}"

    proj = Project(
        id="proj_summary_test",
        name="輕量列表測試",
        original_filename="demo.mp4",
        media_path="/nonexistent/moved/demo.mp4",
        asr_model="mlx-community/Qwen3-ASR-1.7B-8bit",
        status=JobStatus.COMPLETED,
        media_info=MediaInfo(duration=12.5, width=1920, height=1080, fps=30.0, has_video=True, has_audio=True),
        cues=[
            SubtitleCue(id="c1", start=0.0, end=1.0, spoken_text="第一句"),
            SubtitleCue(id="c2", start=1.0, end=2.0, spoken_text="第二句"),
        ],
    )
    st.save_project(proj)
    meta_file = st.project_meta_file(proj.id)
    before_raw = meta_file.read_text(encoding="utf-8")

    res = client.get("/api/projects")
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 1
    assert items[0]["id"] == "proj_summary_test"
    assert items[0]["cue_count"] == 2
    assert items[0]["media_info"]["width"] == 1920
    assert "cues" not in items[0]

    assert meta_file.read_text(encoding="utf-8") == before_raw
    assert json.loads(before_raw)["media_path"] == "/nonexistent/moved/demo.mp4"


def test_frontend_es_module_dag_and_modular_css_assets(client: TestClient):
    """Enforce strictly acyclic ES module imports (zero cycles, zero missing exports) and modular CSS serving."""
    from backend.config import FRONTEND_DIR

    files = [FRONTEND_DIR / "app.js", *sorted((FRONTEND_DIR / "js").glob("*.js"))]
    assert len(files) >= 15

    graph: dict[Path, list[tuple[Path, list[str]]]] = {}
    exports_map: dict[Path, set[str]] = {}
    for f in files:
        src = f.read_text(encoding="utf-8")
        exports_map[f.resolve()] = set(
            re.findall(r"export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)", src)
        )
        deps: list[tuple[Path, list[str]]] = []
        for m in re.finditer(r"import\s*\{([^}]+)\}\s*from\s*['\"](\.[^'\"]+)['\"]", src):
            names = [n.strip().split(" as ")[0].strip() for n in m.group(1).split(",") if n.strip()]
            target = (f.parent / m.group(2)).resolve()
            deps.append((target, names))
        graph[f.resolve()] = deps

    for src_file, deps in graph.items():
        for target, names in deps:
            assert target in exports_map, f"Missing target module {target} imported by {src_file}"
            missing = [n for n in names if n not in exports_map[target]]
            assert not missing, f"{src_file.name} imports missing symbols {missing} from {target.name}"

    WHITE, GRAY, BLACK = 0, 1, 2
    color = {k: WHITE for k in graph}

    def dfs(node: Path, trail: list[Path]) -> None:
        color[node] = GRAY
        for nxt, _ in graph[node]:
            assert color[nxt] != GRAY, f"Circular ES module import detected: {[p.name for p in trail + [nxt]]}"
            if color[nxt] == WHITE:
                dfs(nxt, trail + [nxt])
        color[node] = BLACK

    for node in graph:
        if color[node] == WHITE:
            dfs(node, [node])

    for rel in (
        "/static/styles.css",
        "/static/styles/tokens.css",
        "/static/styles/base.css",
        "/static/styles/layout.css",
        "/static/styles/player.css",
        "/static/styles/editor.css",
        "/static/styles/modals.css",
        "/static/styles/simple.css",
        "/static/app.js",
        "/static/js/bus.js",
        "/static/js/simpleMode.js",
    ):
        r = client.get(rel)
        assert r.status_code == 200, f"Failed to serve {rel}: {r.status_code}"


def test_api_security_path_traversal_range_416_model_allowlist_and_bounds(
    client: TestClient, upload_sample_project
):
    from backend.storage import project_dir

    # 1. Path traversal must be rejected
    with pytest.raises(ValueError):
        project_dir("..")
    with pytest.raises(ValueError):
        project_dir("../settings.json")
    assert client.delete("/api/projects/..").status_code in (400, 404, 405)

    pid = upload_sample_project("安全測試.mp4")

    # 2. Dot filename in hardsubs must not return HTTP 500
    assert client.get(f"/api/projects/{pid}/hardsubs/.").status_code in (400, 404)
    assert client.delete(f"/api/projects/{pid}/hardsubs/.").status_code in (400, 404)

    # 3. Inverted Range header must return 416
    r416 = client.get(f"/api/projects/{pid}/media", headers={"Range": "bytes=100-50"})
    assert r416.status_code == 416

    # 4. Unbounded max_chars_per_line=0 must be rejected with 422
    r_bad_chars = client.post(f"/api/projects/{pid}/transcribe", json={"max_chars_per_line": 0})
    assert r_bad_chars.status_code == 422

    # 5. Unauthorized models rejected in PUT /api/settings and /transcribe
    cur_settings = client.get("/api/settings").json()
    bad_settings = {**cur_settings, "llm_model": "evil-org/arbitrary-repo"}
    assert client.put("/api/settings", json=bad_settings).status_code == 400
    assert client.post(f"/api/projects/{pid}/transcribe", json={"asr_model": "evil-org/arbitrary-asr"}).status_code == 400

    assert client.delete(f"/api/projects/{pid}").status_code == 200


def test_api_model_cache_inspection_and_safe_deletion(client: TestClient, monkeypatch, tmp_path: Path):
    from backend import model_registry as mr

    fake_hub = tmp_path / "hf_hub_cache"
    fake_hub.mkdir(parents=True)
    monkeypatch.setattr(mr, "get_hf_cache_dir", lambda: fake_hub)

    # Create two mock cached curated models
    repo_a = "mlx-community/Qwen3-ASR-0.6B-8bit"
    repo_b = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
    dir_a = fake_hub / f"models--{repo_a.replace('/', '--')}"
    dir_b = fake_hub / f"models--{repo_b.replace('/', '--')}"
    (dir_a / "snapshots" / "abc").mkdir(parents=True)
    (dir_b / "snapshots" / "def").mkdir(parents=True)
    (dir_a / "snapshots" / "abc" / "weights.bin").write_bytes(b"x" * 2048)
    (dir_b / "snapshots" / "def" / "weights.bin").write_bytes(b"y" * 4096)

    # Unauthorized repo_id must be rejected with 400
    assert client.delete("/api/models/cache?repo_id=evil-org/not-allowed").status_code == 400

    # Delete single curated model
    del_a = client.delete(f"/api/models/cache?repo_id={repo_a}")
    assert del_a.status_code == 200
    assert del_a.json()["deleted"] is True
    assert del_a.json()["freed_bytes"] >= 2048
    assert not dir_a.exists()
    assert dir_b.exists()

    # Deleting again returns 404
    assert client.delete(f"/api/models/cache?repo_id={repo_a}").status_code == 404

    # Clear all remaining curated models
    del_all = client.delete("/api/models/cache/all")
    assert del_all.status_code == 200
    assert del_all.json()["deleted_count"] == 1
    assert del_all.json()["freed_bytes"] >= 4096
    assert not dir_b.exists()
