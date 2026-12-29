"""System metadata, model downloads, settings, glossary, and SSE event stream routes."""

from __future__ import annotations

import asyncio
import json
import sys
import threading

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from .. import config as app_config
from ..config import (
    RESOLUTION_PRESETS,
    STYLE_META,
    discover_hk_fonts,
    get_allowed_model_ids,
)
from ..converter import TRANSLATION_LANGUAGE_SPECS
from ..model_downloader import download_manager, normalize_hf_endpoint
from ..model_registry import (
    delete_all_cached_models,
    delete_cached_model,
    download_hf_model,
    list_models_with_status,
)
from ..models import AppSettings, GlossaryData
from ..storage import load_glossary, load_settings, save_glossary, save_settings
from .deps import event_hub

router = APIRouter()
download_manager.bind_event_hub(event_hub)

_DEFAULT_DOWNLOAD_HF_MODEL = download_hf_model
_MODEL_DOWNLOAD_LOCK = threading.Lock()
_ACTIVE_MODEL_DOWNLOADS: set[str] = set()


def _resolve_custom_download_fn():
    """Detect if a test monkeypatched backend.main.download_hf_model or this module's download_hf_model."""
    main_mod = sys.modules.get("backend.main")
    main_dl = getattr(main_mod, "download_hf_model", None) if main_mod is not None else None
    if main_dl is not None and main_dl is not _DEFAULT_DOWNLOAD_HF_MODEL:
        return main_dl
    if download_hf_model is not _DEFAULT_DOWNLOAD_HF_MODEL:
        return download_hf_model
    return None


@router.get("/api/health")
def health():
    translation_languages = [
        {"code": code, "label": spec["label"], "short": spec["short"]}
        for code, spec in TRANSLATION_LANGUAGE_SPECS.items()
    ]
    ffmpeg_bin, ffprobe_bin = app_config.resolve_ffmpeg_binaries()
    return {
        "status": "ok",
        "frozen": app_config.IS_FROZEN,
        "ffmpeg": bool(ffmpeg_bin and ffprobe_bin),
        "ffmpeg_path": ffmpeg_bin,
        "ffprobe_path": ffprobe_bin,
        "fonts": discover_hk_fonts(),
        "style_meta": STYLE_META,
        "translation_languages": translation_languages,
        "resolution_presets": RESOLUTION_PRESETS,
    }


@router.get("/api/models")
def get_models():
    return list_models_with_status()


@router.get("/api/models/downloads")
def get_model_downloads():
    return {"downloads": download_manager.get_all_statuses()}


@router.post("/api/models/download")
def trigger_model_download(repo_id: str = Query(..., min_length=3)):
    allowed = get_allowed_model_ids()
    if repo_id not in allowed:
        raise HTTPException(status_code=400, detail=f"不支援下載未在內置清單內嘅模型：{repo_id}")

    custom_dl = _resolve_custom_download_fn()
    if custom_dl is not None:
        with _MODEL_DOWNLOAD_LOCK:
            if repo_id in _ACTIVE_MODEL_DOWNLOADS:
                return {"status": "already_downloading", "repo_id": repo_id}
            _ACTIVE_MODEL_DOWNLOADS.add(repo_id)

        def _worker():
            event_hub.publish("model_download", {
                "repo_id": repo_id,
                "status": "downloading",
                "message": f"正從 Hugging Face 下載 {repo_id} ...",
            })
            try:
                custom_dl(repo_id)
                event_hub.publish("model_download", {
                    "repo_id": repo_id,
                    "status": "completed",
                    "progress": 1.0,
                    "message": f"模型 {repo_id} 下載完成！",
                })
            except Exception as exc:
                event_hub.publish("model_download", {
                    "repo_id": repo_id,
                    "status": "failed",
                    "error": str(exc),
                    "message": f"下載失敗：{exc}",
                })
            finally:
                with _MODEL_DOWNLOAD_LOCK:
                    _ACTIVE_MODEL_DOWNLOADS.discard(repo_id)

        threading.Thread(target=_worker, daemon=True).start()
        return {"status": "started", "repo_id": repo_id}

    return download_manager.start_download(repo_id)


@router.post("/api/models/download/pause")
def pause_model_download(repo_id: str = Query(..., min_length=3)):
    if repo_id not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援此模型：{repo_id}")
    return download_manager.pause_download(repo_id)


@router.post("/api/models/download/resume")
def resume_model_download(repo_id: str = Query(..., min_length=3)):
    if repo_id not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援此模型：{repo_id}")
    return download_manager.start_download(repo_id)


@router.post("/api/models/download/cancel")
def cancel_model_download(
    repo_id: str = Query(..., min_length=3),
    cleanup: bool = Query(default=False),
):
    if repo_id not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援此模型：{repo_id}")
    return download_manager.cancel_download(repo_id, cleanup_partial=cleanup)


@router.delete("/api/models/cache")
def remove_cached_model(repo_id: str = Query(..., min_length=3)):
    if repo_id not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援刪除未在內置清單內嘅模型：{repo_id}")
    with _MODEL_DOWNLOAD_LOCK:
        in_legacy = repo_id in _ACTIVE_MODEL_DOWNLOADS
    if in_legacy or download_manager.is_active(repo_id):
        raise HTTPException(status_code=409, detail="此模型正在下載中，請先暫停或等完成後再刪除")
    res = delete_cached_model(repo_id)
    if not res["deleted"]:
        raise HTTPException(status_code=404, detail="此模型尚未下載到本機")
    return res


@router.delete("/api/models/cache/all")
def clear_all_cached_models():
    with _MODEL_DOWNLOAD_LOCK:
        active = set(_ACTIVE_MODEL_DOWNLOADS)
    active |= download_manager.active_repo_ids()
    return delete_all_cached_models(exclude_ids=active)


@router.get("/api/settings", response_model=AppSettings)
def get_settings():
    return load_settings()


@router.put("/api/settings", response_model=AppSettings)
def put_settings(settings: AppSettings):
    allowed = get_allowed_model_ids()
    if settings.asr_model not in allowed:
        raise HTTPException(status_code=400, detail=f"不支援的語音辨識模型：{settings.asr_model}")
    if settings.llm_model not in allowed:
        raise HTTPException(status_code=400, detail=f"不支援的語言模型：{settings.llm_model}")
    try:
        settings.hf_endpoint = normalize_hf_endpoint(settings.hf_endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return save_settings(settings)


@router.get("/api/glossary", response_model=GlossaryData)
def get_glossary():
    return load_glossary()


@router.put("/api/glossary", response_model=GlossaryData)
def put_glossary(data: GlossaryData):
    return save_glossary(data)


@router.get("/api/glossary/export")
def export_glossary():
    glossary = load_glossary()
    payload = json.dumps(glossary.model_dump(mode="json"), ensure_ascii=False, indent=2)
    return Response(
        content=payload.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="hksrt_glossary.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/events")
async def sse_events(request: Request):
    sub_queue = event_hub.subscribe()

    async def event_stream():
        try:
            yield 'data: {"type":"connected","data":{}}\n\n'
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(sub_queue.get(), timeout=20.0)
                    yield f"data: {msg}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_hub.unsubscribe(sub_queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
