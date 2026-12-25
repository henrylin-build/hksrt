"""Tests for style presets CRUD, burn jobs queue/cleanup, field-level edit protection, and automatic backups."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.models import SubtitleCue
from backend.queue_manager import _merge_cue_field_updates


def test_api_style_presets_crud_and_builtin_protection(client: TestClient):
    presets_res = client.get("/api/style-presets")
    assert presets_res.status_code == 200
    builtin_presets = presets_res.json()
    assert len(builtin_presets) >= 4
    assert any(p["id"] == "builtin_en_editorial" for p in builtin_presets)

    # Cannot delete built-in preset
    assert client.delete("/api/style-presets/builtin_en_editorial").status_code == 400

    # Create custom preset
    create_p = client.post(
        "/api/style-presets",
        json={
            "name": "美股英文財經風",
            "options": {
                "style": "english",
                "font_size": 46,
                "text_color": "#FFFFFF",
                "bg_enabled": True,
                "bg_opacity": 0.75,
                "pos_y": 0.80,
                "output_resolution": "1080p",
                "output_fps": "60",
            },
        },
    )
    assert create_p.status_code == 200
    created_id = create_p.json()["preset"]["id"]
    assert create_p.json()["presets"][0]["id"] == created_id

    # Overwriting by same name updates in place rather than duplicating
    overwrite_p = client.post(
        "/api/style-presets",
        json={"name": "美股英文財經風", "options": {"style": "english", "font_size": 50}},
    )
    assert overwrite_p.status_code == 200
    assert overwrite_p.json()["preset"]["id"] == created_id
    assert overwrite_p.json()["preset"]["options"]["font_size"] == 50

    # Delete custom preset
    del_custom = client.delete(f"/api/style-presets/{created_id}")
    assert del_custom.status_code == 200
    assert all(p["id"] != created_id for p in del_custom.json()["presets"])


def test_api_burn_jobs_queue_and_clear_completed(
    client: TestClient, isolated_data_dir: Path, upload_sample_project
):
    import backend.storage as st

    pid = upload_sample_project("burn_queue_test.mp4")

    jobs_res = client.get("/api/burn-jobs")
    assert jobs_res.status_code == 200
    assert isinstance(jobs_res.json(), list)

    hs_dir = isolated_data_dir / "projects" / pid / "hardsubs"
    hs_dir.mkdir(parents=True, exist_ok=True)
    dummy_mp4 = hs_dir / "test_done.mp4"
    dummy_mp4.write_bytes(b"0" * 2048)

    proj_obj = st.load_project(pid)
    proj_obj.hardsub_outputs = [{"filename": "test_done.mp4", "style": "spoken", "size_bytes": 2048}]
    st.save_project(proj_obj)

    clear_res = client.delete("/api/burn-jobs/completed")
    assert clear_res.status_code == 200
    assert clear_res.json()["deleted_count"] == 1
    assert clear_res.json()["freed_bytes"] == 2048
    assert not dummy_mp4.exists()


def test_field_level_merge_preserves_user_edits():
    """Field-level merge keeps edited English proper nouns intact while merging another track."""
    latest_cues = [
        SubtitleCue(
            id="c1",
            start=0.0,
            end=2.0,
            english_text="Anta and Xtep are winning in China",
            spoken_text="",
            translated_text="",
        )
    ]
    stale_computed = [
        SubtitleCue(
            id="c1",
            start=0.0,
            end=2.0,
            english_text="Enter and X-step are winning in China",
            spoken_text="",
            translated_text="安踏和特步正在中國勝出",
        )
    ]
    merged = _merge_cue_field_updates(latest_cues, stale_computed, {"translated_text"})
    assert merged[0].english_text == "Anta and Xtep are winning in China"
    assert merged[0].translated_text == "安踏和特步正在中國勝出"

    # fill_empty_fields copies English only when blank
    blank_en_latest = [
        SubtitleCue(id="c1", start=0.0, end=2.0, spoken_text="Anta and Xtep", english_text="")
    ]
    preserved = _merge_cue_field_updates(
        blank_en_latest,
        [SubtitleCue(id="c1", start=0.0, end=2.0, spoken_text="安踏同特步", english_text="Anta and Xtep")],
        {"spoken_text"},
        fill_empty_fields={"english_text"},
    )
    assert preserved[0].english_text == "Anta and Xtep"
    assert preserved[0].spoken_text == "安踏同特步"


def test_api_automatic_backups_and_one_click_restore(client: TestClient, upload_sample_project):
    pid = upload_sample_project("finance_brief.mp4", source_language="en")

    client.put(
        f"/api/projects/{pid}/cues",
        json={
            "active_style": "english",
            "cues": [
                {
                    "id": "c1",
                    "start": 0.0,
                    "end": 1.8,
                    "english_text": "Anta and Xtep beat Nike in constant currency",
                    "spoken_text": "",
                    "written_text": "",
                }
            ],
        },
    )

    conv = client.post(
        f"/api/projects/{pid}/convert",
        json={"direction": "spoken_to_written", "engine": "rules"},
    )
    assert conv.status_code == 200

    baks_res = client.get(f"/api/projects/{pid}/backups")
    assert baks_res.status_code == 200
    backups = baks_res.json()["backups"]
    assert len(backups) >= 1
    bak_id = backups[0]["id"]

    # Simulate accidental overwrite of English text
    client.put(
        f"/api/projects/{pid}/cues",
        json={
            "active_style": "english",
            "cues": [
                {
                    "id": "c1",
                    "start": 0.0,
                    "end": 1.8,
                    "english_text": "WIPED",
                    "spoken_text": "",
                    "written_text": "",
                }
            ],
        },
    )

    rest = client.post(f"/api/projects/{pid}/backups/{bak_id}/restore")
    assert rest.status_code == 200
    assert rest.json()["project"]["cues"][0]["english_text"] == "Anta and Xtep beat Nike in constant currency"
