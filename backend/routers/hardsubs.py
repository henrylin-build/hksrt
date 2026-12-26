"""Style presets, text overlays, WYSIWYG subtitle preview, and hardsub burn-in job routes."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from ..config import RESOLUTION_PRESETS, get_style_filename_tag
from ..media import format_effective_fps_label
from ..models import (
    BurnInOptions,
    StylePreset,
    StylePresetCreateRequest,
    SubtitlePreviewRequest,
    TextOverlay,
    UpdateTextOverlaysRequest,
)
from ..renderer import render_subtitle_overlay_bytes
from ..storage import (
    delete_style_preset,
    load_style_presets,
    project_dir,
    save_project,
    update_project_if_exists,
    upsert_style_preset,
)
from .deps import content_disposition, get_project_or_404, queue_manager, safe_filename

router = APIRouter()


@router.get("/api/style-presets", response_model=list[StylePreset])
def get_style_presets():
    return load_style_presets()


@router.post("/api/style-presets")
def create_style_preset(req: StylePresetCreateRequest):
    try:
        preset, presets = upsert_style_preset(req.name, req.options)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "preset": preset.model_dump(mode="json"),
        "presets": [p.model_dump(mode="json") for p in presets],
    }


@router.put("/api/style-presets/{preset_id}")
def update_style_preset(preset_id: str, req: StylePresetCreateRequest):
    existing = load_style_presets()
    if not any(p.id == preset_id for p in existing):
        raise HTTPException(status_code=404, detail="找不到此樣式預設")
    try:
        preset, presets = upsert_style_preset(req.name, req.options, preset_id=preset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "preset": preset.model_dump(mode="json"),
        "presets": [p.model_dump(mode="json") for p in presets],
    }


@router.delete("/api/style-presets/{preset_id}")
def remove_style_preset(preset_id: str):
    err, presets = delete_style_preset(preset_id)
    if err == "not_found":
        raise HTTPException(status_code=404, detail="找不到此樣式預設")
    if err == "builtin":
        raise HTTPException(status_code=400, detail="內置預設不可刪除（但可以編輯後以同名覆蓋更新）")
    return {
        "deleted": preset_id,
        "presets": [p.model_dump(mode="json") for p in presets],
    }


@router.put("/api/projects/{project_id}/text-overlays", response_model=list[TextOverlay])
def save_text_overlays(project_id: str, body: UpdateTextOverlaysRequest):
    updated = update_project_if_exists(
        project_id,
        lambda proj: setattr(proj, "text_overlays", body.text_overlays),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return updated.text_overlays


@router.put("/api/projects/{project_id}/burn-options", response_model=BurnInOptions)
def save_burn_options(project_id: str, options: BurnInOptions):
    updated = update_project_if_exists(
        project_id,
        lambda proj: setattr(proj, "burn_in_options", options),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return updated.burn_in_options


@router.post("/api/projects/{project_id}/subtitle-preview")
def render_subtitle_preview(project_id: str, req: SubtitlePreviewRequest):
    """Render a pixel-exact PNG subtitle overlay using the exact same renderer as FFmpeg burn-in."""
    proj = get_project_or_404(project_id)
    vw = proj.media_info.width or 1920
    vh = proj.media_info.height or 1080
    long_side = max(vw, vh)
    if long_side > 960:
        ratio = 960.0 / long_side
        pw = max(64, int(round(vw * ratio)))
        ph = max(64, int(round(vh * ratio)))
    else:
        pw, ph = vw, vh

    png_bytes = render_subtitle_overlay_bytes(
        pw,
        ph,
        req.primary_text,
        req.secondary_text,
        req.options,
        highlights=req.highlights,
        active_word_index=req.active_word_index,
        text_overlays=req.text_overlays,
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/api/projects/{project_id}/burn-in")
def trigger_burn_in(project_id: str, options: BurnInOptions):
    proj = get_project_or_404(project_id)
    if not proj.media_info.has_video:
        raise HTTPException(status_code=400, detail="純音訊檔案無法燒錄硬字幕")
    has_extra_overlays = any(ov.visible and (ov.text or "").strip() for ov in (proj.text_overlays or []))
    if not proj.cues and not has_extra_overlays:
        raise HTTPException(status_code=400, detail="未有字幕或額外文字可供燒錄")

    proj.burn_in_options = options
    save_project(proj)
    tr_tag = safe_filename(proj.translated_language) if proj.translated_language else "譯文"
    style_tag = get_style_filename_tag(options.style.value, tr_tag, kind="burn")
    res_tag = {
        str(p["id"]): str(p["short"])
        for p in RESOLUTION_PRESETS
    }.get(options.output_resolution, "原畫質")
    fps_tag = format_effective_fps_label(proj.media_info.fps, options.output_fps)
    out_name = f"{safe_filename(proj.name)}_硬字幕_{style_tag}_{res_tag}_{fps_tag}.mp4"
    job = queue_manager.enqueue_burn_in(project_id, options, out_name)
    return {"status": "queued", "filename": out_name, "job": job}


@router.get("/api/burn-jobs")
def get_burn_jobs():
    return queue_manager.list_burn_jobs()


@router.delete("/api/burn-jobs/completed")
def clear_completed_burn_jobs():
    return queue_manager.clear_completed_burn_jobs()


@router.post("/api/burn-jobs/{job_id}/cancel")
def cancel_burn_job(job_id: str):
    ok = queue_manager.cancel_burn_job(job_id)
    return {"cancelled": ok, "job_id": job_id}


@router.get("/api/projects/{project_id}/hardsubs/{filename}")
def download_hardsub(project_id: str, filename: str):
    get_project_or_404(project_id)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="無效的檔案名稱")
    target = project_dir(project_id) / "hardsubs" / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="找不到已燒錄嘅硬字幕影片")
    return FileResponse(
        target,
        media_type="video/mp4",
        headers={"Content-Disposition": content_disposition(safe_name)},
    )


@router.delete("/api/projects/{project_id}/hardsubs/{filename}")
def delete_hardsub(project_id: str, filename: str):
    proj = get_project_or_404(project_id)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="無效的檔案名稱")
    if queue_manager.has_active_burn_job(project_id, safe_name):
        raise HTTPException(status_code=409, detail="此影片正在燒錄或排隊中，請先取消任務")
    target = project_dir(project_id) / "hardsubs" / safe_name
    if target.is_file():
        target.unlink(missing_ok=True)
    proj.hardsub_outputs = [
        x for x in proj.hardsub_outputs if x.get("filename") != safe_name
    ]
    save_project(proj)
    queue_manager.remove_burn_job_record(project_id, safe_name)
    return {"deleted": safe_name}
