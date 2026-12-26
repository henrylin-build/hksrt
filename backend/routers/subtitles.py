"""Subtitle editing, backup/restore, import/export, proofreading, conversion, translation, and highlight routes."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response

from ..config import get_allowed_model_ids, get_default_english_font_path, get_style_filename_tag
from ..converter import convert_cues
from ..exporter import (
    decode_subtitle_bytes,
    export_ass,
    export_json,
    export_srt,
    export_txt,
    export_vtt,
    parse_srt_vtt,
)
from ..glossary import apply_glossary_to_cues
from ..highlighter import highlight_cues
from ..models import (
    ConvertRequest,
    FindReplaceRequest,
    HighlightRequest,
    JobStatus,
    Project,
    ProofreadRequest,
    ReferenceScriptRequest,
    StyleMode,
    TranslateRequest,
    UpdateCuesRequest,
    VarietyCalloutsRequest,
)
from ..proofreader import proofread_cues
from ..storage import (
    create_cues_backup,
    list_cues_backups,
    load_glossary,
    restore_cues_backup,
    update_project_if_exists,
)
from ..variety import generate_variety_callouts, merge_variety_overlays
from .deps import content_disposition, get_project_or_404, queue_manager, safe_filename

router = APIRouter()

_ACTIVE_TRANSCRIBE_STATUSES = {
    JobStatus.QUEUED,
    JobStatus.EXTRACTING,
    JobStatus.TRANSCRIBING,
    JobStatus.POSTPROCESSING,
    JobStatus.PROOFREADING,
    JobStatus.CONVERTING,
}


def _validate_optional_llm_model(llm_model: str | None) -> None:
    if llm_model and llm_model not in get_allowed_model_ids():
        raise HTTPException(status_code=400, detail=f"不支援的本地 AI 模型：{llm_model}")


@router.get("/api/projects/{project_id}/backups")
def get_project_backups(project_id: str):
    get_project_or_404(project_id)
    return {"backups": list_cues_backups(project_id)}


@router.post("/api/projects/{project_id}/backups/{backup_id}/restore")
def restore_project_backup(project_id: str, backup_id: str):
    restored = restore_cues_backup(project_id, backup_id)
    if not restored:
        raise HTTPException(status_code=404, detail="找不到此項目或備份版本")
    return {
        "project": restored.model_dump(mode="json"),
        "backups": list_cues_backups(project_id),
    }


@router.put("/api/projects/{project_id}/cues", response_model=Project)
def update_cues(project_id: str, body: UpdateCuesRequest):
    sorted_cues = sorted(body.cues, key=lambda c: (c.start, c.end))

    def _mut(proj: Project) -> None:
        proj.cues = sorted_cues
        if body.active_style is not None:
            proj.active_style = body.active_style

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return updated


@router.post("/api/projects/{project_id}/import-subtitles")
async def import_project_subtitles(
    project_id: str,
    file: UploadFile = File(...),
    style: str = Form("auto"),
):
    # Verify existence & busy state before reading upload
    initial = get_project_or_404(project_id)
    if initial.status in _ACTIVE_TRANSCRIBE_STATUSES:
        raise HTTPException(status_code=409, detail="項目正在進行語音辨識，請等候完成或取消後再匯入字幕檔")

    orig_name = file.filename or "subtitles.srt"
    ext = Path(orig_name).suffix.lower()
    if ext not in (".srt", ".vtt"):
        raise HTTPException(
            status_code=400,
            detail=f"不支援嘅字幕格式：{ext or '(無副檔名)'}（請上傳 .srt 或 .vtt 檔案）",
        )

    raw = await file.read()
    if not raw or not raw.strip():
        raise HTTPException(status_code=400, detail="字幕檔案內容為空")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="字幕檔案過大（上限 20MB）")

    text = decode_subtitle_bytes(raw)
    cues, resolved_style = parse_srt_vtt(text, target_style=style)
    if not cues:
        raise HTTPException(
            status_code=400,
            detail="未能從檔案中解析任何有效字幕時間軸，請確認係標準 SRT 或 WebVTT 格式",
        )

    conflict = {"busy": False}

    def _mut(proj: Project) -> None:
        if proj.status in _ACTIVE_TRANSCRIBE_STATUSES:
            conflict["busy"] = True
            return
        if proj.cues:
            create_cues_backup(proj, reason=f"匯入字幕檔前 ({orig_name})")
        proj.cues = cues
        proj.active_style = resolved_style
        proj.proofread_changes = []
        if resolved_style == StyleMode.ENGLISH:
            proj.source_language = "en"
            if not proj.burn_in_options.font_path:
                en_font = get_default_english_font_path()
                if en_font:
                    proj.burn_in_options.font_path = en_font
        elif resolved_style in (
            StyleMode.SPOKEN,
            StyleMode.WRITTEN,
            StyleMode.BILINGUAL,
            StyleMode.SPOKEN_EN,
            StyleMode.WRITTEN_EN,
        ):
            proj.source_language = "yue"
        if proj.status != JobStatus.COMPLETED:
            proj.status = JobStatus.COMPLETED
            proj.progress = 1.0
            proj.error = None
        proj.stage_message = f"已匯入 {len(cues)} 句字幕（{orig_name}）"

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    if conflict["busy"]:
        raise HTTPException(status_code=409, detail="項目正在進行語音辨識，請等候完成或取消後再匯入字幕檔")
    return {
        "imported_count": len(cues),
        "detected_style": resolved_style.value,
        "filename": orig_name,
        "project": updated.model_dump(mode="json"),
    }


@router.post("/api/projects/{project_id}/apply-glossary", response_model=Project)
def apply_glossary_endpoint(project_id: str):
    glossary = load_glossary()

    def _mut(proj: Project) -> None:
        proj.cues = apply_glossary_to_cues(
            proj.cues,
            glossary,
            strip_trailing_punct=proj.strip_trailing_punct,
        )

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return updated


@router.post("/api/projects/{project_id}/find-replace")
def find_replace_cues(project_id: str, req: FindReplaceRequest):
    if not req.find_text:
        proj = get_project_or_404(project_id)
        return {"replaced_count": 0, "project": proj.model_dump(mode="json")}

    flags = 0 if req.case_sensitive else re.IGNORECASE
    pattern = re.compile(re.escape(req.find_text), flags=flags)
    hits = {"total": 0}

    def _mut(proj: Project) -> None:
        total_hits = 0
        for cue in proj.cues:
            if req.target_field in ("spoken_text", "both", "all"):
                cue.spoken_text, n1 = pattern.subn(lambda _: req.replace_text, cue.spoken_text)
                total_hits += n1
            if req.target_field in ("written_text", "both", "all"):
                cue.written_text, n2 = pattern.subn(lambda _: req.replace_text, cue.written_text)
                total_hits += n2
            if req.target_field in ("english_text", "all"):
                cue.english_text, n3 = pattern.subn(lambda _: req.replace_text, cue.english_text)
                total_hits += n3
            if req.target_field in ("translated_text", "all"):
                cue.translated_text, n4 = pattern.subn(lambda _: req.replace_text, cue.translated_text)
                total_hits += n4
        hits["total"] = total_hits

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return {"replaced_count": hits["total"], "project": updated.model_dump(mode="json")}


@router.put("/api/projects/{project_id}/reference-script")
def update_reference_script(project_id: str, req: ReferenceScriptRequest):
    cleaned = (req.reference_script or "").strip()

    def _mut(proj: Project) -> None:
        proj.reference_script = cleaned

    updated = update_project_if_exists(project_id, _mut)
    if not updated:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return {"reference_script": updated.reference_script, "length": len(updated.reference_script)}


@router.post("/api/projects/{project_id}/proofread")
def proofread_project(project_id: str, req: ProofreadRequest):
    _validate_optional_llm_model(req.llm_model)
    proj = get_project_or_404(project_id)
    if not proj.cues:
        raise HTTPException(status_code=400, detail="未有任何字幕可以校對")

    if req.reference_script is not None:
        cleaned_ref = req.reference_script.strip()
        updated_ref = update_project_if_exists(project_id, lambda p: setattr(p, "reference_script", cleaned_ref))
        if not updated_ref:
            raise HTTPException(status_code=404, detail="找不到此項目")
        proj = updated_ref

    effective_script = proj.reference_script

    if req.engine == "rules":
        glossary = load_glossary()
        new_cues, changes = proofread_cues(
            proj.cues,
            engine="rules",
            target_field=req.target_field,
            glossary=glossary,
            reference_script=effective_script,
            strip_trailing_punct=proj.strip_trailing_punct,
        )

        def _apply_rules(p: Project) -> None:
            if p.cues and changes:
                create_cues_backup(p, reason="規則文字校對前")
            p.cues = new_cues
            p.proofread_changes = changes

        updated = update_project_if_exists(project_id, _apply_rules)
        if not updated:
            raise HTTPException(status_code=404, detail="找不到此項目")
        return {
            "status": "completed",
            "changes_count": len(changes),
            "changes": changes,
            "project": updated.model_dump(mode="json"),
        }

    queue_manager.enqueue_proofread(
        project_id,
        engine="local_llm",
        target_field=req.target_field,
        llm_model=req.llm_model,
        reference_script=effective_script,
    )
    return {"status": "queued", "project_id": project_id}


@router.post("/api/projects/{project_id}/convert")
def convert_project_style(project_id: str, req: ConvertRequest):
    _validate_optional_llm_model(req.llm_model)
    proj = get_project_or_404(project_id)
    if not proj.cues:
        raise HTTPException(status_code=400, detail="未有任何字幕可以轉換")

    is_cross_language = req.direction in ("to_english", "english_to_spoken", "english_to_written")
    if req.engine == "rules" and not is_cross_language:
        glossary = load_glossary()
        converted_cues = convert_cues(
            proj.cues,
            direction=req.direction,
            engine="rules",
            glossary=glossary,
            strip_trailing_punct=proj.strip_trailing_punct,
        )
        next_style = StyleMode.WRITTEN if req.direction == "spoken_to_written" else StyleMode.SPOKEN

        def _apply_conv(p: Project) -> None:
            if p.cues:
                create_cues_backup(p, reason=f"規則轉換前 ({req.direction})")
            p.cues = converted_cues
            p.active_style = next_style

        updated = update_project_if_exists(project_id, _apply_conv)
        if not updated:
            raise HTTPException(status_code=404, detail="找不到此項目")
        return {"status": "completed", "project": updated.model_dump(mode="json")}

    # Local MLX LLM runs asynchronously in the worker queue with SSE progress
    queue_manager.enqueue_conversion(
        project_id,
        direction=req.direction,
        engine="local_llm",
        llm_model=req.llm_model,
    )
    return {"status": "queued", "project_id": project_id}


@router.post("/api/projects/{project_id}/translate")
def translate_project_subtitles(project_id: str, req: TranslateRequest):
    _validate_optional_llm_model(req.llm_model)
    proj = get_project_or_404(project_id)
    if not proj.cues:
        raise HTTPException(status_code=400, detail="未有任何字幕可以對譯")
    target_lang = (req.target_language or "").strip()
    if not target_lang:
        raise HTTPException(status_code=400, detail="請指定目標對譯語言")

    queue_manager.enqueue_translate(
        project_id,
        target_language=target_lang,
        source_field=req.source_field,
        display_mode=req.display_mode,
        llm_model=req.llm_model,
    )
    return {"status": "queued", "project_id": project_id, "target_language": target_lang}


@router.post("/api/projects/{project_id}/auto-highlight")
def auto_highlight_project(project_id: str, req: HighlightRequest):
    _validate_optional_llm_model(req.llm_model)
    proj = get_project_or_404(project_id)
    if not proj.cues:
        raise HTTPException(status_code=400, detail="未有任何字幕可以標記重點")

    if req.engine == "rules":
        new_cues, hl_count = highlight_cues(
            proj.cues,
            engine="rules",
            target_field=req.target_field,
            source_language=proj.source_language,
            max_per_cue=req.max_per_cue,
        )
        hl_by_id = {c.id: c.highlights for c in new_cues}

        def _apply_hl(p: Project) -> None:
            p.cues = [
                c.model_copy(update={"highlights": hl_by_id[c.id]}) if c.id in hl_by_id else c
                for c in p.cues
            ]
            p.burn_in_options.emphasis_enabled = True

        updated = update_project_if_exists(project_id, _apply_hl)
        if not updated:
            raise HTTPException(status_code=404, detail="找不到此項目")
        return {
            "status": "completed",
            "highlighted_count": hl_count,
            "project": updated.model_dump(mode="json"),
        }

    queue_manager.enqueue_highlight(
        project_id,
        engine="local_llm",
        target_field=req.target_field,
        llm_model=req.llm_model,
        max_per_cue=req.max_per_cue,
    )
    return {"status": "queued", "project_id": project_id}


@router.post("/api/projects/{project_id}/variety-callouts")
def generate_project_variety_callouts(project_id: str, req: VarietyCalloutsRequest):
    _validate_optional_llm_model(req.llm_model)
    proj = get_project_or_404(project_id)
    if not proj.cues:
        raise HTTPException(status_code=400, detail="未有任何字幕可以生成綜藝花字")

    if req.engine == "rules":
        hl_count = 0
        hl_by_id: dict[str, list[str]] = {}
        working_cues = proj.cues
        if req.also_highlight_keywords:
            working_cues, hl_count = highlight_cues(
                proj.cues,
                engine="rules",
                target_field=req.target_field,
                source_language=proj.source_language,
                max_per_cue=2,
            )
            hl_by_id = {c.id: c.highlights for c in working_cues}
        generated = generate_variety_callouts(
            working_cues,
            engine="rules",
            target_field=req.target_field,
            source_language=proj.source_language,
            media_info=proj.media_info,
            max_callouts=req.max_callouts,
        )
        added = {"count": 0}

        def _apply_var(p: Project) -> None:
            if hl_by_id:
                p.cues = [
                    c.model_copy(update={"highlights": hl_by_id[c.id]}) if c.id in hl_by_id else c
                    for c in p.cues
                ]
                p.burn_in_options.emphasis_enabled = True
            kept_count = (
                sum(1 for ov in p.text_overlays if not ov.id.startswith("ov_ai_"))
                if req.replace_existing_ai
                else len(p.text_overlays)
            )
            p.text_overlays = merge_variety_overlays(
                p.text_overlays,
                generated,
                replace_existing_ai=req.replace_existing_ai,
            )
            added["count"] = max(0, len(p.text_overlays) - kept_count)

        updated = update_project_if_exists(project_id, _apply_var)
        if not updated:
            raise HTTPException(status_code=404, detail="找不到此項目")
        return {
            "status": "completed",
            "generated_count": added["count"],
            "highlighted_count": hl_count,
            "project": updated.model_dump(mode="json"),
        }

    queue_manager.enqueue_variety_callouts(
        project_id,
        engine="local_llm",
        target_field=req.target_field,
        llm_model=req.llm_model,
        max_callouts=req.max_callouts,
        replace_existing_ai=req.replace_existing_ai,
        also_highlight_keywords=req.also_highlight_keywords,
    )
    return {"status": "queued", "project_id": project_id}


@router.get("/api/projects/{project_id}/export")
def export_subtitles(
    project_id: str,
    fmt: str = Query("srt", pattern="^(srt|vtt|ass|txt|json)$"),
    style: StyleMode = Query(StyleMode.SPOKEN),
):
    proj = get_project_or_404(project_id)

    tr_label = safe_filename(proj.translated_language) if proj.translated_language else "譯文"
    style_suffix = get_style_filename_tag(style.value, tr_label, kind="export")
    base_name = safe_filename(proj.name)

    if fmt == "srt":
        content = export_srt(proj.cues, style=style, source_language=proj.source_language)
        media_type = "application/x-subrip; charset=utf-8"
    elif fmt == "vtt":
        content = export_vtt(proj.cues, style=style, source_language=proj.source_language)
        media_type = "text/vtt; charset=utf-8"
    elif fmt == "ass":
        content = export_ass(
            proj.cues,
            style=style,
            source_language=proj.source_language,
            width=proj.media_info.width or 1920,
            height=proj.media_info.height or 1080,
        )
        media_type = "text/plain; charset=utf-8"
    elif fmt == "txt":
        content = export_txt(proj.cues, style=style, source_language=proj.source_language)
        media_type = "text/plain; charset=utf-8"
    else:
        content = export_json(proj.cues)
        media_type = "application/json; charset=utf-8"

    dl_name = f"{base_name}_{style_suffix}.{fmt}"
    return Response(
        content=content.encode("utf-8-sig" if fmt == "srt" else "utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": content_disposition(dl_name)},
    )
