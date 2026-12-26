"""Project CRUD, upload, transcription triggers, waveform, and Range media streaming routes."""

from __future__ import annotations

import mimetypes
import shutil
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import ValidationError

from ..config import ALLOWED_MEDIA_EXTENSIONS, get_allowed_model_ids
from ..media import compute_waveform, extract_preview_audio_wav, probe_media
from ..models import JobStatus, Project, TranscribeTriggerRequest
from ..storage import (
    delete_project,
    list_project_summaries,
    load_settings,
    project_dir,
    save_project,
    update_project_if_exists,
)
from .deps import get_project_or_404, queue_manager, stream_file_with_range

router = APIRouter()


@router.get("/api/projects")
def get_projects():
    # Lightweight summary list for sidebar/queue (avoids full cue/word Pydantic validation)
    return list_project_summaries()


@router.post("/api/projects/upload")
async def upload_projects(
    files: list[UploadFile] = File(...),
    asr_model: Optional[str] = Form(None),
    source_language: Optional[Literal["yue", "en"]] = Form(None),
    target_style: Optional[Literal["spoken", "written", "pure_written", "both", "english", "spoken_en", "written_en", "all"]] = Form(None),
    enable_proofread: Optional[bool] = Form(None),
    proofread_engine: Optional[Literal["rules", "local_llm"]] = Form(None),
    convert_engine: Optional[Literal["rules", "local_llm"]] = Form(None),
    max_chars_per_line: Optional[int] = Form(None, ge=6, le=60),
    strip_trailing_punct: Optional[bool] = Form(None),
    fast_speech_mode: Optional[bool] = Form(None),
    auto_start: bool = Form(False),
):
    settings = load_settings()
    if asr_model and asr_model not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援的語音辨識模型：{asr_model}")
    created: list[dict] = []

    for up in files:
        orig_name = up.filename or "untitled.mp4"
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_MEDIA_EXTENSIONS:
            await up.close()
            raise HTTPException(
                status_code=400,
                detail=f"唔支援檔案格式「{ext or orig_name}」。支援格式：MP4, MOV, MKV, WebM, MP3, M4A, WAV 等。",
            )

        pid = f"proj_{uuid.uuid4().hex[:10]}"
        pdir = project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        dest_path = pdir / f"source{ext}"

        try:
            with dest_path.open("wb") as out_f:
                while True:
                    chunk = await up.read(1024 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
        except Exception as exc:
            shutil.rmtree(pdir, ignore_errors=True)
            raise HTTPException(status_code=500, detail=f"寫入上傳檔案失敗：{exc}")
        finally:
            await up.close()

        try:
            media_info = probe_media(dest_path)
            proj = Project(
                id=pid,
                name=Path(orig_name).stem,
                original_filename=orig_name,
                media_path=str(dest_path),
                media_info=media_info,
                status=JobStatus.QUEUED if auto_start else JobStatus.COMPLETED,
                stage_message="已加入隊列，等候處理..." if auto_start else "已上傳，等候開始轉錄",
                asr_model=asr_model or settings.asr_model,
                source_language=source_language or settings.default_source_language,
                target_style=target_style or settings.default_target_style,
                enable_proofread=(
                    settings.enable_proofread if enable_proofread is None else enable_proofread
                ),
                proofread_engine=proofread_engine or settings.default_proofread_engine,
                convert_engine=convert_engine or settings.default_convert_engine,
                max_chars_per_line=max_chars_per_line or settings.max_chars_per_line,
                strip_trailing_punct=(
                    settings.strip_trailing_punct if strip_trailing_punct is None else strip_trailing_punct
                ),
                fast_speech_mode=bool(fast_speech_mode) if fast_speech_mode is not None else False,
            )
        except ValidationError as exc:
            shutil.rmtree(pdir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=f"上傳參數無效：{exc}")
        except Exception as exc:
            shutil.rmtree(pdir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=f"無法讀取影片/音訊檔案「{orig_name}」：{exc}")

        save_project(proj)
        if auto_start:
            queue_manager.enqueue_transcription(pid)
        created.append(proj.model_dump(mode="json"))

    return {"projects": created}


@router.get("/api/projects/{project_id}", response_model=Project)
def get_project(project_id: str):
    return get_project_or_404(project_id)


@router.delete("/api/projects/{project_id}")
def remove_project(project_id: str):
    queue_manager.cancel_project(project_id, purge_burn_jobs=True)
    if not delete_project(project_id):
        raise HTTPException(status_code=404, detail="找不到此項目")
    return {"deleted": project_id}


@router.post("/api/projects/{project_id}/transcribe")
def re_transcribe(project_id: str, body: Optional[TranscribeTriggerRequest] = None):
    if body and body.asr_model and body.asr_model not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援的語音辨識模型：{body.asr_model}")

    def _mut(proj: Project) -> None:
        if not body:
            return
        if body.asr_model:
            proj.asr_model = body.asr_model
        if body.source_language:
            proj.source_language = body.source_language
        if body.target_style:
            proj.target_style = body.target_style
        if body.enable_proofread is not None:
            proj.enable_proofread = body.enable_proofread
        if body.proofread_engine:
            proj.proofread_engine = body.proofread_engine
        if body.convert_engine:
            proj.convert_engine = body.convert_engine
        if body.max_chars_per_line is not None:
            proj.max_chars_per_line = body.max_chars_per_line
        if body.strip_trailing_punct is not None:
            proj.strip_trailing_punct = body.strip_trailing_punct
        if body.fast_speech_mode is not None:
            proj.fast_speech_mode = body.fast_speech_mode

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    queue_manager.enqueue_transcription(project_id)
    return {"status": "queued", "project_id": project_id}


@router.post("/api/projects/{project_id}/cancel")
def cancel_project(project_id: str):
    queue_manager.cancel_project(project_id)
    return {"status": "cancelled", "project_id": project_id}


@router.get("/api/projects/{project_id}/waveform")
def get_waveform(project_id: str, bins: int = Query(240, ge=40, le=800)):
    proj = get_project_or_404(project_id)
    if not proj.audio_path or not Path(proj.audio_path).exists():
        return {"peaks": []}
    return {"peaks": compute_waveform(Path(proj.audio_path), num_bins=bins)}


@router.get("/api/projects/{project_id}/media")
def stream_media(project_id: str, request: Request):
    proj = get_project_or_404(project_id)
    media_path = Path(proj.media_path)
    if not media_path.exists():
        raise HTTPException(status_code=404, detail="找不到媒體檔案")

    content_type = mimetypes.guess_type(str(media_path))[0] or "application/octet-stream"
    if media_path.suffix.lower() == ".mov":
        content_type = "video/mp4"
    return stream_file_with_range(media_path, request, content_type)


@router.get("/api/projects/{project_id}/audio")
def stream_preview_audio(project_id: str, request: Request):
    """Serve clean 48kHz stereo PCM WAV audio in a single continuous stream for artifact-free preview."""
    proj = get_project_or_404(project_id)
    media_path = Path(proj.media_path)
    if not media_path.exists():
        raise HTTPException(status_code=404, detail="找不到媒體檔案")

    pdir = project_dir(project_id)
    preview_wav = pdir / "preview_audio_48k.wav"
    if not preview_wav.exists():
        try:
            extract_preview_audio_wav(media_path, preview_wav)
            legacy_wav = pdir / "preview_audio.wav"
            if legacy_wav.exists():
                legacy_wav.unlink(missing_ok=True)
        except Exception as exc:
            if proj.audio_path and Path(proj.audio_path).exists():
                preview_wav = Path(proj.audio_path)
            else:
                raise HTTPException(status_code=500, detail=f"無法產生預覽音軌：{exc}")

    return stream_file_with_range(preview_wav, request, "audio/wav", allow_full_open_range=True)
