"""Sequential background worker queue for GPU-bound ASR / LLM / FFmpeg tasks."""

from __future__ import annotations

import queue
import threading
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from .asr import rescale_cue_timings, transcribe_cantonese, unload_asr_models
from .burn_in import burn_in_hardsubs
from .burn_queue import BurnQueueStore
from .config import get_default_english_font_path
from .converter import convert_cues, translate_cues_to_language
from .events import EventHub
from .highlighter import highlight_cues
from .llm import unload_mlx_llm
from .media import (
    compute_target_resolution,
    extract_audio_wav,
    extract_slowed_audio_wav,
    format_effective_fps_label,
    probe_media,
)
from .model_downloader import ModelDownloadCancelledError, ModelDownloadPausedError
from .models import BurnInOptions, JobStatus, Project, StyleMode, SubtitleCue, utc_now_iso
from .proofreader import proofread_cues
from .storage import (
    create_cues_backup,
    list_projects,
    load_glossary,
    load_project,
    load_settings,
    project_dir,
    save_project,
    update_project_if_exists,
)
from .variety import generate_variety_callouts, merge_variety_overlays


def _merge_cue_field_updates(
    latest_cues: list[SubtitleCue],
    computed_cues: list[SubtitleCue],
    fields: set[str],
    *,
    fill_empty_fields: Optional[set[str]] = None,
) -> list[SubtitleCue]:
    """Merge only specified fields from computed_cues onto latest_cues (matched by cue.id).

    Prevents background jobs from overwriting user edits on other tracks or timestamps.
    `fill_empty_fields` are copied only if the latest cue's field is currently blank.
    """
    by_id = {c.id: c for c in computed_cues}
    fill_set = fill_empty_fields or set()
    merged: list[SubtitleCue] = []
    for cur in latest_cues:
        src = by_id.get(cur.id)
        if not src:
            merged.append(cur)
            continue
        updates: dict[str, Any] = {}
        for f in fields:
            updates[f] = getattr(src, f)
        for f in fill_set:
            cur_val = getattr(cur, f, "")
            src_val = getattr(src, f, "")
            if not str(cur_val or "").strip() and str(src_val or "").strip():
                updates[f] = src_val
        merged.append(cur.model_copy(update=updates) if updates else cur)
    return merged


class BatchQueueManager:
    """Sequential background worker for GPU-bound ASR / LLM / FFmpeg tasks."""

    def __init__(self, events: EventHub) -> None:
        self.events = events
        self._task_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._cancelled_projects: set[str] = set()
        self._burn_store = BurnQueueStore(events, self._emit_project)
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None

    def _recover_interrupted_projects(self) -> None:
        """Mark orphaned in-progress projects from a prior server restart as failed so UI does not stay stuck."""
        active_statuses = {
            JobStatus.QUEUED,
            JobStatus.EXTRACTING,
            JobStatus.TRANSCRIBING,
            JobStatus.POSTPROCESSING,
            JobStatus.PROOFREADING,
            JobStatus.CONVERTING,
        }
        for project in list_projects():
            if project.status in active_statuses:
                project.status = JobStatus.FAILED
                project.error = "伺服器曾重啟，上次處理已中斷"
                project.stage_message = "上次處理因伺服器重啟而中斷，請按「重新辨識」繼續"
                save_project(project)

    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._recover_interrupted_projects()
        self._stop_event.clear()
        self._worker = threading.Thread(target=self._run_loop, name="hksrt-worker", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._task_queue.put({"kind": "shutdown"})

    def enqueue_transcription(self, project_id: str) -> None:
        self._cancelled_projects.discard(project_id)
        project = load_project(project_id)
        if project:
            project.status = JobStatus.QUEUED
            project.progress = 0.0
            project.error = None
            project.stage_message = "已加入批量處理隊列，等候處理..."
            save_project(project)
            self._emit_project(project)
        self._task_queue.put({"kind": "transcribe", "project_id": project_id})

    def enqueue_conversion(
        self,
        project_id: str,
        direction: str,
        engine: str,
        llm_model: Optional[str] = None,
    ) -> None:
        self._task_queue.put({
            "kind": "convert",
            "project_id": project_id,
            "direction": direction,
            "engine": engine,
            "llm_model": llm_model,
        })

    def enqueue_translate(
        self,
        project_id: str,
        target_language: str,
        source_field: str = "auto",
        display_mode: str = "bilingual",
        llm_model: Optional[str] = None,
    ) -> None:
        self._task_queue.put({
            "kind": "translate",
            "project_id": project_id,
            "target_language": target_language,
            "source_field": source_field,
            "display_mode": display_mode,
            "llm_model": llm_model,
        })

    def enqueue_highlight(
        self,
        project_id: str,
        engine: str = "local_llm",
        target_field: str = "auto",
        llm_model: Optional[str] = None,
        max_per_cue: int = 2,
    ) -> None:
        self._task_queue.put({
            "kind": "highlight",
            "project_id": project_id,
            "engine": engine,
            "target_field": target_field,
            "llm_model": llm_model,
            "max_per_cue": max_per_cue,
        })

    def enqueue_variety_callouts(
        self,
        project_id: str,
        engine: str = "local_llm",
        target_field: str = "auto",
        llm_model: Optional[str] = None,
        max_callouts: int = 5,
        replace_existing_ai: bool = True,
        also_highlight_keywords: bool = False,
    ) -> None:
        self._task_queue.put({
            "kind": "variety_callouts",
            "project_id": project_id,
            "engine": engine,
            "target_field": target_field,
            "llm_model": llm_model,
            "max_callouts": max_callouts,
            "replace_existing_ai": replace_existing_ai,
            "also_highlight_keywords": also_highlight_keywords,
        })

    def enqueue_proofread(
        self,
        project_id: str,
        engine: str,
        target_field: str = "spoken_text",
        llm_model: Optional[str] = None,
        reference_script: Optional[str] = None,
    ) -> None:
        self._task_queue.put({
            "kind": "proofread",
            "project_id": project_id,
            "engine": engine,
            "target_field": target_field,
            "llm_model": llm_model,
            "reference_script": reference_script,
        })

    def enqueue_burn_in(
        self,
        project_id: str,
        options: BurnInOptions,
        output_filename: str,
    ) -> dict[str, Any]:
        job_record = self._burn_store.create_queued_job(project_id, options, output_filename)
        self._task_queue.put({
            "kind": "burn_in",
            "job_id": job_record["id"],
            "project_id": project_id,
            "options": options.model_dump(mode="json"),
            "output_filename": output_filename,
        })
        return job_record

    def cancel_burn_job(self, job_id: str) -> bool:
        return self._burn_store.cancel_job(job_id)

    def list_burn_jobs(self) -> list[dict[str, Any]]:
        return self._burn_store.list_jobs()

    def remove_burn_job_record(self, project_id: str, filename: str) -> None:
        self._burn_store.remove_record(project_id, filename)

    def has_active_burn_job(self, project_id: str, filename: str) -> bool:
        return self._burn_store.has_active_job(project_id, filename)

    def clear_completed_burn_jobs(self) -> dict[str, int]:
        return self._burn_store.clear_completed()

    def cancel_project(self, project_id: str, *, purge_burn_jobs: bool = False) -> None:
        self._cancelled_projects.add(project_id)
        if purge_burn_jobs:
            self._burn_store.remove_project_jobs(project_id)

        def _mark_cancelled(proj: Project) -> None:
            if proj.status in (JobStatus.QUEUED, JobStatus.EXTRACTING):
                proj.status = JobStatus.CANCELLED
                proj.stage_message = "已取消"

        updated = update_project_if_exists(project_id, _mark_cancelled)
        if updated and updated.status == JobStatus.CANCELLED:
            self._emit_project(updated)

    def _emit_project(self, project: Project) -> None:
        self.events.publish("project_update", {
            "id": project.id,
            "status": project.status.value,
            "progress": round(project.progress, 3),
            "stage_message": project.stage_message,
            "error": project.error,
            "cue_count": len(project.cues),
            "active_style": project.active_style.value,
            "hardsub_outputs": project.hardsub_outputs,
            "updated_at": project.updated_at,
        })

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                task = self._task_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            kind = task.get("kind")
            if kind == "shutdown":
                break
            try:
                if kind == "transcribe":
                    self._handle_transcribe(task["project_id"])
                elif kind == "proofread":
                    self._handle_proofread(task)
                elif kind == "convert":
                    self._handle_convert(task)
                elif kind == "translate":
                    self._handle_translate(task)
                elif kind == "highlight":
                    self._handle_highlight(task)
                elif kind == "variety_callouts":
                    self._handle_variety_callouts(task)
                elif kind == "burn_in":
                    self._handle_burn_in(task)
            except Exception as exc:
                traceback.print_exc()
                self.events.publish("task_error", {
                    "project_id": task.get("project_id"),
                    "kind": kind,
                    "error": str(exc),
                })
            finally:
                self._task_queue.task_done()

    def _handle_transcribe(self, project_id: str) -> None:
        if project_id in self._cancelled_projects:
            return
        project = load_project(project_id)
        if not project:
            return

        settings = load_settings()
        glossary = load_glossary()

        def _persist_progress(
            status: Optional[JobStatus] = None,
            progress: Optional[float] = None,
            stage_message: Optional[str] = None,
            **extra_updates: Any,
        ) -> Optional[Project]:
            def _mut(latest: Project) -> None:
                if status is not None:
                    latest.status = status
                if progress is not None:
                    latest.progress = progress
                if stage_message is not None:
                    latest.stage_message = stage_message
                for k, v in extra_updates.items():
                    setattr(latest, k, v)

            updated = update_project_if_exists(project_id, _mut)
            if updated:
                self._emit_project(updated)
            return updated

        try:
            if project.cues:
                create_cues_backup(project, reason="重新辨識前")

            # Stage 1: Probe & extract 16kHz mono WAV
            if not _persist_progress(JobStatus.EXTRACTING, 0.05, "正在抽取 16kHz 音軌..."):
                return

            media_path = Path(project.media_path)
            media_info = project.media_info
            if not media_info.duration:
                media_info = probe_media(media_path)

            wav_path = project_dir(project_id) / "audio_16k.wav"
            extract_audio_wav(media_path, wav_path)
            _persist_progress(audio_path=str(wav_path), media_info=media_info)

            def _abort_if_cancelled() -> bool:
                if project_id in self._cancelled_projects:
                    _persist_progress(JobStatus.CANCELLED, stage_message="已取消")
                    return True
                return load_project(project_id) is None

            if _abort_if_cancelled():
                return

            # Free any cached local LLM before loading ASR to protect Apple Silicon Unified Memory
            unload_mlx_llm()

            # Stage 2: MLX Whisper / Qwen3-ASR (Hong Kong Cantonese or English)
            lang_label = "英文" if project.source_language == "en" else "香港廣東話"
            asr_tempo = 0.85 if project.fast_speech_mode else 1.0
            slow_wav_path = project_dir(project_id) / "audio_16k_slow.wav"
            asr_wav_path = wav_path

            def on_asr_progress(pct: float, msg: str) -> None:
                _persist_progress(progress=0.15 + 0.52 * pct, stage_message=msg)

            is_en_source = project.source_language == "en"
            asr_target = "english" if is_en_source else ("written" if project.target_style in ("written", "written_en") else "spoken")
            try:
                if project.fast_speech_mode:
                    if not _persist_progress(
                        JobStatus.EXTRACTING,
                        0.11,
                        "已啟用加速影片補償：正產生 0.85× 慢速辨識音軌...",
                    ):
                        return
                    asr_wav_path = extract_slowed_audio_wav(wav_path, slow_wav_path, tempo=asr_tempo)

                speed_tag = "（0.85× 快語速補償）" if project.fast_speech_mode else ""
                if not _persist_progress(
                    JobStatus.TRANSCRIBING,
                    0.15,
                    f"正在用 {project.asr_model} 進行{lang_label}語音辨識{speed_tag}...",
                ):
                    return

                cues = transcribe_cantonese(
                    asr_wav_path,
                    model_id=project.asr_model,
                    glossary=glossary,
                    source_language=project.source_language,
                    target_style=asr_target,
                    max_chars_per_line=project.max_chars_per_line,
                    strip_trailing_punct=project.strip_trailing_punct,
                    condition_on_previous_text=settings.condition_on_previous_text,
                    progress_cb=on_asr_progress,
                )
            finally:
                if project.fast_speech_mode:
                    slow_wav_path.unlink(missing_ok=True)

            if project.fast_speech_mode and cues:
                cues = rescale_cue_timings(
                    cues,
                    asr_tempo,
                    max_duration=media_info.duration or None,
                )

            proofread_changes: list[dict] = []
            fallback_notes: list[str] = []
            if not _persist_progress(
                JobStatus.POSTPROCESSING,
                0.68,
                f"已辨識 {len(cues)} 句{lang_label}字幕...",
                cues=cues,
                proofread_changes=[],
            ):
                return

            if _abort_if_cancelled():
                return

            # Release ASR + ForcedAligner before downstream local LLM stages (critical on 8GB/16GB M1/M2 Macs)
            will_use_llm = bool(
                cues
                and (
                    (project.enable_proofread and project.proofread_engine == "local_llm")
                    or project.target_style == "pure_written"
                    or (is_en_source and project.target_style in ("spoken", "written", "spoken_en", "written_en", "both", "all"))
                    or (not is_en_source and project.convert_engine == "local_llm" and project.target_style in ("both", "all"))
                    or (not is_en_source and project.target_style in ("english", "spoken_en", "written_en", "all"))
                )
            )
            if will_use_llm:
                unload_asr_models()

            # Reload latest reference_script in case user edited it during ASR
            refreshed = load_project(project_id)
            if not refreshed:
                return
            current_ref_script = refreshed.reference_script

            # Stage 3: Text Proofreading (with automatic rules fallback if local LLM fails/offline)
            if cues and project.enable_proofread:
                engine_label = "本地 AI 語境" if project.proofread_engine == "local_llm" else ("英文規則" if is_en_source else "港式同音規則")
                if not _persist_progress(
                    JobStatus.PROOFREADING,
                    0.72,
                    f"正在進行{lang_label}文字校對（{engine_label}）...",
                ):
                    return

                def on_proofread_progress(pct: float, msg: str) -> None:
                    _persist_progress(progress=0.72 + 0.12 * pct, stage_message=msg)

                primary_field = "english_text" if is_en_source else ("written_text" if asr_target == "written" else "spoken_text")
                proofread_warnings: list[str] = []
                try:
                    cues, proofread_changes = proofread_cues(
                        cues,
                        engine=project.proofread_engine,
                        target_field=primary_field,
                        llm_model=settings.llm_model,
                        glossary=glossary,
                        reference_script=current_ref_script,
                        strip_trailing_punct=project.strip_trailing_punct,
                        progress_cb=on_proofread_progress,
                        warnings_out=proofread_warnings,
                    )
                    for w in proofread_warnings:
                        if w not in fallback_notes:
                            fallback_notes.append(w)
                except (ModelDownloadPausedError, ModelDownloadCancelledError):
                    raise
                except Exception:
                    if project.proofread_engine == "local_llm":
                        fallback_notes.append("AI 校對暫不可用，已自動改用規則校對")
                        cues, proofread_changes = proofread_cues(
                            cues,
                            engine="rules",
                            target_field=primary_field,
                            glossary=glossary,
                            reference_script=current_ref_script,
                            strip_trailing_punct=project.strip_trailing_punct,
                        )
                    else:
                        raise
                if not _persist_progress(cues=cues, proofread_changes=proofread_changes):
                    return

            if _abort_if_cancelled():
                return

            # Stage 4: Style Conversion & Bilingual / English / Pure Standard Written Chinese
            next_active_style = project.active_style
            next_translated_language = project.translated_language
            set_default_en_font = False
            if cues:
                ts = project.target_style
                if not _persist_progress(JobStatus.CONVERTING, 0.84, "正在轉換字幕風格..."):
                    return

                def _make_conv_cb(base: float, span: float):
                    def _cb(pct: float, msg: str) -> None:
                        _persist_progress(progress=base + span * pct, stage_message=msg)
                    return _cb

                if ts == "pure_written":
                    cues, short_label, _ = translate_cues_to_language(
                        cues,
                        target_language="zh-Hant",
                        source_field="english_text" if is_en_source else "spoken_text",
                        source_language=project.source_language,
                        llm_model=settings.llm_model,
                        glossary=glossary,
                        strip_trailing_punct=project.strip_trailing_punct,
                        progress_cb=_make_conv_cb(0.85, 0.13),
                    )
                    next_translated_language = short_label
                    next_active_style = StyleMode.TRANSLATED
                elif is_en_source:
                    if ts in ("spoken", "spoken_en", "both", "all"):
                        cues = convert_cues(
                            cues,
                            direction="english_to_spoken",
                            engine="local_llm",
                            llm_model=settings.llm_model,
                            glossary=glossary,
                            strip_trailing_punct=project.strip_trailing_punct,
                            progress_cb=_make_conv_cb(0.85, 0.08),
                        )
                    if ts in ("written", "written_en", "both", "all"):
                        cues = convert_cues(
                            cues,
                            direction="english_to_written",
                            engine="local_llm",
                            llm_model=settings.llm_model,
                            glossary=glossary,
                            strip_trailing_punct=project.strip_trailing_punct,
                            progress_cb=_make_conv_cb(0.93, 0.06),
                        )
                    if ts == "spoken_en":
                        next_active_style = StyleMode.SPOKEN_EN
                    elif ts == "written_en":
                        next_active_style = StyleMode.WRITTEN_EN
                    elif ts == "spoken":
                        next_active_style = StyleMode.SPOKEN
                    elif ts == "written":
                        next_active_style = StyleMode.WRITTEN
                    else:
                        next_active_style = StyleMode.ENGLISH
                    set_default_en_font = next_active_style == StyleMode.ENGLISH
                else:
                    direction = "written_to_spoken" if asr_target == "written" else "spoken_to_written"
                    if ts in ("both", "all"):
                        try:
                            cues = convert_cues(
                                cues,
                                direction=direction,
                                engine=project.convert_engine,
                                llm_model=settings.llm_model,
                                glossary=glossary,
                                strip_trailing_punct=project.strip_trailing_punct,
                                progress_cb=_make_conv_cb(0.84, 0.07),
                            )
                        except (ModelDownloadPausedError, ModelDownloadCancelledError):
                            raise
                        except Exception:
                            if project.convert_engine == "local_llm":
                                fallback_notes.append("AI 風格轉換暫不可用，已自動改用規則轉換")
                                cues = convert_cues(
                                    cues,
                                    direction=direction,
                                    engine="rules",
                                    glossary=glossary,
                                    strip_trailing_punct=project.strip_trailing_punct,
                                )
                            else:
                                raise
                    else:
                        cues = convert_cues(
                            cues,
                            direction=direction,
                            engine="rules",
                            glossary=glossary,
                            strip_trailing_punct=project.strip_trailing_punct,
                        )

                    if ts in ("english", "spoken_en", "written_en", "all"):
                        cues = convert_cues(
                            cues,
                            direction="to_english",
                            engine="local_llm",
                            llm_model=settings.llm_model,
                            glossary=glossary,
                            strip_trailing_punct=project.strip_trailing_punct,
                            progress_cb=_make_conv_cb(0.91, 0.06),
                        )
                        if project.enable_proofread:
                            cues, en_changes = proofread_cues(
                                cues,
                                engine="rules",
                                target_field="english_text",
                                glossary=glossary,
                                strip_trailing_punct=project.strip_trailing_punct,
                            )
                            proofread_changes.extend(en_changes)

                    style_map = {
                        "spoken": StyleMode.SPOKEN,
                        "written": StyleMode.WRITTEN,
                        "both": StyleMode.SPOKEN,
                        "english": StyleMode.ENGLISH,
                        "spoken_en": StyleMode.SPOKEN_EN,
                        "written_en": StyleMode.WRITTEN_EN,
                        "all": StyleMode.SPOKEN_EN,
                    }
                    next_active_style = style_map.get(ts, StyleMode.SPOKEN)

            fix_note = f"（文字校對修正 {len(proofread_changes)} 處）" if proofread_changes else ""
            warn_note = f" · ⚠️ {'；'.join(fallback_notes)}" if fallback_notes else ""
            final_msg = f"完成！共生成 {len(cues)} 句字幕{fix_note}{warn_note}"

            def _finalize(latest: Project) -> None:
                latest.cues = cues
                latest.proofread_changes = proofread_changes
                latest.active_style = next_active_style
                if next_translated_language:
                    latest.translated_language = next_translated_language
                if set_default_en_font and not latest.burn_in_options.font_path:
                    en_font = get_default_english_font_path()
                    if en_font:
                        latest.burn_in_options.font_path = en_font
                latest.status = JobStatus.COMPLETED
                latest.progress = 1.0
                latest.error = None
                latest.stage_message = final_msg

            updated = update_project_if_exists(project_id, _finalize)
            if updated:
                self._emit_project(updated)

        except (ModelDownloadPausedError, ModelDownloadCancelledError) as exc:
            _persist_progress(
                JobStatus.FAILED,
                stage_message=str(exc),
                error=str(exc),
            )
        except Exception as exc:
            _persist_progress(
                JobStatus.FAILED,
                stage_message=f"處理失敗：{exc}",
                error=str(exc),
            )

    def _run_cue_mutation_task(
        self,
        *,
        project_id: str,
        event_name: str,
        start_message: str,
        fail_prefix: str,
        compute_fn: Callable[[Project, Callable[[float, str], None]], dict[str, Any]],
    ) -> None:
        """Shared lifecycle for background cue mutation tasks (proofread, convert, translate, highlight).

        Handles load -> emit running -> compute -> reload latest -> optional backup ->
        field-level merge -> save -> emit completed/failed without overwriting concurrent edits.
        """
        project = load_project(project_id)
        if not project:
            return
        self.events.publish(event_name, {
            "project_id": project_id,
            "status": "running",
            "progress": 0.05,
            "message": start_message,
        })
        try:
            def on_prog(pct: float, msg: str) -> None:
                self.events.publish(event_name, {
                    "project_id": project_id,
                    "status": "running",
                    "progress": round(pct, 3),
                    "message": msg,
                })

            result = compute_fn(project, on_prog)
            latest = load_project(project_id)
            if not latest:
                return

            backup_reason = result.get("backup_reason")
            if backup_reason and latest.cues:
                create_cues_backup(latest, reason=backup_reason)

            updated_fields: set[str] = set(result["updated_fields"])
            fill_empty: set[str] = set(result.get("fill_empty_fields") or ())
            apply_meta = result.get("apply_meta")

            def _apply(cur_proj: Project) -> None:
                cur_proj.cues = _merge_cue_field_updates(
                    cur_proj.cues,
                    result["computed_cues"],
                    updated_fields,
                    fill_empty_fields=fill_empty,
                )
                if apply_meta:
                    apply_meta(cur_proj)

            saved = update_project_if_exists(project_id, _apply)
            if not saved:
                return
            self._emit_project(saved)

            payload: dict[str, Any] = {
                "project_id": project_id,
                "status": "completed",
                "progress": 1.0,
                "updated_fields": sorted(updated_fields | fill_empty),
                "message": result["done_message"],
            }
            if result.get("extra_payload"):
                payload.update(result["extra_payload"](saved))
            self.events.publish(event_name, payload)
        except Exception as exc:
            self.events.publish(event_name, {
                "project_id": project_id,
                "status": "failed",
                "progress": 0.0,
                "message": f"{fail_prefix}：{exc}",
                "error": str(exc),
            })

    def _handle_proofread(self, task: dict[str, Any]) -> None:
        project_id = task["project_id"]
        engine = task["engine"]
        target_field = task.get("target_field", "spoken_text")
        llm_model = task.get("llm_model") or load_settings().llm_model
        task_ref_script = task.get("reference_script")
        glossary = load_glossary()

        lang_label = "英文" if target_field == "english_text" else "香港廣東話"
        ref_note = "（已載入參考原稿）" if (task_ref_script or "").strip() else ""

        def _compute(project: Project, on_prog: Callable[[float, str], None]) -> dict[str, Any]:
            ref_script = project.reference_script if task_ref_script is None else task_ref_script
            proofread_warnings: list[str] = []
            new_cues, changes = proofread_cues(
                project.cues,
                engine=engine,
                target_field=target_field,
                llm_model=llm_model,
                glossary=glossary,
                reference_script=ref_script,
                strip_trailing_punct=project.strip_trailing_punct,
                progress_cb=on_prog,
                warnings_out=proofread_warnings,
            )
            # Only merge fields that actually had changes (avoids clobbering concurrent edits on untouched tracks)
            fields = {ch["field"] for ch in changes if ch.get("field")}
            if not fields and target_field not in ("both", "all"):
                fields = {target_field}

            def _apply_meta(latest: Project) -> None:
                latest.proofread_changes = changes

            warn_suffix = f" · ⚠️ {'；'.join(proofread_warnings)}" if proofread_warnings else ""
            return {
                "computed_cues": new_cues,
                "updated_fields": fields,
                "backup_reason": "AI 文字校對前" if changes else None,
                "apply_meta": _apply_meta,
                "done_message": f"文字校對完成！共修正 {len(changes)} 處錯字{warn_suffix}",
                "extra_payload": lambda _latest: {
                    "changes_count": len(changes),
                    "changes": changes,
                    "warnings": proofread_warnings,
                },
            }

        self._run_cue_mutation_task(
            project_id=project_id,
            event_name="proofread_progress",
            start_message=f"開始進行{lang_label}文字校對{ref_note}...",
            fail_prefix="文字校對失敗",
            compute_fn=_compute,
        )

    def _handle_convert(self, task: dict[str, Any]) -> None:
        project_id = task["project_id"]
        direction = task["direction"]
        engine = task["engine"]
        llm_model = task.get("llm_model") or load_settings().llm_model
        glossary = load_glossary()

        start_msg_map = {
            "to_english": "正在用本地 AI 直接將現有字幕翻譯成英文（保留原字幕）...",
            "english_to_spoken": "正在用本地 AI 直接將現有英文字幕翻譯成香港廣東話...",
            "english_to_written": "正在用本地 AI 直接將現有英文字幕翻譯成港式書面語...",
            "spoken_to_written": "正在將廣東話口語轉換成港式書面語...",
            "written_to_spoken": "正在將港式書面語轉換成廣東話口語...",
        }
        done_msg_map = {
            "to_english": "已直接翻譯成英文字幕（原粵語字幕完整保留）！",
            "english_to_spoken": "已直接翻譯成廣東話口語字幕！",
            "english_to_written": "已直接翻譯成港式書面語字幕！",
            "spoken_to_written": "已轉換為港式書面語字幕！",
            "written_to_spoken": "已轉換為廣東話口語字幕！",
        }

        def _compute(project: Project, on_prog: Callable[[float, str], None]) -> dict[str, Any]:
            if engine == "local_llm":
                unload_asr_models()
            new_cues = convert_cues(
                project.cues,
                direction=direction,
                engine=engine,
                llm_model=llm_model,
                glossary=glossary,
                strip_trailing_punct=project.strip_trailing_punct,
                progress_cb=on_prog,
            )
            if direction == "to_english" and project.enable_proofread:
                new_cues, _ = proofread_cues(
                    new_cues,
                    engine="rules",
                    target_field="english_text",
                    glossary=glossary,
                    strip_trailing_punct=project.strip_trailing_punct,
                )
            if direction == "to_english":
                fields, fill_empty = {"english_text"}, set()
            elif direction in ("spoken_to_written", "english_to_written"):
                fields = {"written_text"}
                fill_empty = {"english_text"} if direction == "english_to_written" else set()
            else:
                fields = {"spoken_text"}
                fill_empty = {"english_text"} if direction == "english_to_spoken" else set()

            def _apply_meta(latest: Project) -> None:
                if direction == "to_english":
                    # Preserve user's explicit English/Bilingual view choice (e.g. pure ENGLISH or WRITTEN_EN)
                    if latest.active_style not in (StyleMode.ENGLISH, StyleMode.SPOKEN_EN, StyleMode.WRITTEN_EN):
                        latest.active_style = (
                            StyleMode.SPOKEN_EN if any(c.spoken_text for c in latest.cues) else StyleMode.ENGLISH
                        )
                elif direction == "english_to_written":
                    if latest.active_style not in (StyleMode.WRITTEN, StyleMode.WRITTEN_EN):
                        latest.active_style = (
                            StyleMode.WRITTEN_EN if any(c.english_text for c in latest.cues) else StyleMode.WRITTEN
                        )
                elif direction == "english_to_spoken":
                    if latest.active_style not in (StyleMode.SPOKEN, StyleMode.SPOKEN_EN):
                        latest.active_style = (
                            StyleMode.SPOKEN_EN if any(c.english_text for c in latest.cues) else StyleMode.SPOKEN
                        )
                elif direction == "spoken_to_written":
                    if latest.active_style not in (StyleMode.WRITTEN, StyleMode.BILINGUAL, StyleMode.WRITTEN_EN):
                        latest.active_style = StyleMode.WRITTEN
                else:
                    if latest.active_style not in (StyleMode.SPOKEN, StyleMode.BILINGUAL, StyleMode.SPOKEN_EN):
                        latest.active_style = StyleMode.SPOKEN

            return {
                "computed_cues": new_cues,
                "updated_fields": fields,
                "fill_empty_fields": fill_empty,
                "backup_reason": f"字幕轉換前 ({direction})",
                "apply_meta": _apply_meta,
                "done_message": done_msg_map.get(direction, "轉換完成！"),
                "extra_payload": lambda latest: {"active_style": latest.active_style.value},
            }

        self._run_cue_mutation_task(
            project_id=project_id,
            event_name="convert_progress",
            start_message=start_msg_map.get(direction, "正在轉換字幕..."),
            fail_prefix="轉換失敗",
            compute_fn=_compute,
        )

    def _handle_translate(self, task: dict[str, Any]) -> None:
        project_id = task["project_id"]
        target_language = task["target_language"]
        source_field = task.get("source_field", "auto")
        display_mode = task.get("display_mode", "bilingual")
        llm_model = task.get("llm_model") or load_settings().llm_model
        glossary = load_glossary()

        def _compute(project: Project, on_prog: Callable[[float, str], None]) -> dict[str, Any]:
            unload_asr_models()
            new_cues, short_label, dest_field = translate_cues_to_language(
                project.cues,
                target_language=target_language,
                source_field=source_field,
                source_language=project.source_language,
                llm_model=llm_model,
                glossary=glossary,
                strip_trailing_punct=project.strip_trailing_punct,
                progress_cb=on_prog,
            )
            fill_empty = {"english_text"} if dest_field in ("spoken_text", "written_text") else set()

            def _apply_meta(latest: Project) -> None:
                has_en = any((c.english_text or "").strip() for c in latest.cues)
                if dest_field == "translated_text":
                    latest.translated_language = short_label
                    latest.active_style = (
                        StyleMode.TRANSLATED
                        if display_mode == "translated_only"
                        else StyleMode.SOURCE_TRANSLATED
                    )
                elif dest_field == "english_text":
                    if display_mode == "translated_only":
                        latest.active_style = StyleMode.ENGLISH
                    elif source_field == "written_text":
                        latest.active_style = StyleMode.WRITTEN_EN
                    else:
                        latest.active_style = StyleMode.SPOKEN_EN
                elif dest_field == "written_text":
                    if display_mode == "translated_only":
                        latest.active_style = StyleMode.WRITTEN
                    elif latest.source_language == "en" or source_field == "english_text" or has_en:
                        latest.active_style = StyleMode.WRITTEN_EN
                    else:
                        latest.active_style = StyleMode.BILINGUAL
                else:
                    if display_mode == "translated_only":
                        latest.active_style = StyleMode.SPOKEN
                    elif latest.source_language == "en" or source_field == "english_text" or has_en:
                        latest.active_style = StyleMode.SPOKEN_EN
                    else:
                        latest.active_style = StyleMode.BILINGUAL

            return {
                "computed_cues": new_cues,
                "updated_fields": {dest_field},
                "fill_empty_fields": fill_empty,
                "backup_reason": f"對譯「{short_label}」前",
                "apply_meta": _apply_meta,
                "done_message": f"對譯「{short_label}」完成！",
                "extra_payload": lambda latest: {
                    "translated_language": short_label,
                    "active_style": latest.active_style.value,
                },
            }

        self._run_cue_mutation_task(
            project_id=project_id,
            event_name="translate_progress",
            start_message=f"開始使用本地 AI 對譯字幕至「{target_language}」...",
            fail_prefix="對譯失敗",
            compute_fn=_compute,
        )

    def _handle_highlight(self, task: dict[str, Any]) -> None:
        project_id = task["project_id"]
        engine = task.get("engine", "local_llm")
        target_field = task.get("target_field", "auto")
        llm_model = task.get("llm_model") or load_settings().llm_model
        max_per_cue = int(task.get("max_per_cue", 2))

        def _compute(project: Project, on_prog: Callable[[float, str], None]) -> dict[str, Any]:
            hl_warnings: list[str] = []
            new_cues, hl_count = highlight_cues(
                project.cues,
                engine=engine,
                target_field=target_field,
                source_language=project.source_language,
                llm_model=llm_model,
                max_per_cue=max_per_cue,
                progress_cb=on_prog,
                warnings_out=hl_warnings,
            )

            def _apply_meta(latest: Project) -> None:
                latest.burn_in_options.emphasis_enabled = True

            warn_note = f" · ⚠️ {'；'.join(hl_warnings)}" if hl_warnings else ""
            return {
                "computed_cues": new_cues,
                "updated_fields": {"highlights"},
                "apply_meta": _apply_meta,
                "done_message": f"AI 重點分析完成！已標記 {hl_count} 句重點字幕（可逐詞微調）{warn_note}",
                "extra_payload": lambda _latest: {
                    "highlighted_count": hl_count,
                    "warnings": hl_warnings,
                },
            }

        self._run_cue_mutation_task(
            project_id=project_id,
            event_name="highlight_progress",
            start_message="開始用本地 AI 分析對白重點關鍵詞...",
            fail_prefix="AI 重點分析失敗",
            compute_fn=_compute,
        )

    def _handle_variety_callouts(self, task: dict[str, Any]) -> None:
        project_id = task["project_id"]
        engine = task.get("engine", "local_llm")
        target_field = task.get("target_field", "auto")
        llm_model = task.get("llm_model") or load_settings().llm_model
        max_callouts = int(task.get("max_callouts", 5))
        replace_existing_ai = bool(task.get("replace_existing_ai", True))
        also_highlight = bool(task.get("also_highlight_keywords", False))

        def _compute(project: Project, on_prog: Callable[[float, str], None]) -> dict[str, Any]:
            unload_asr_models()
            warnings: list[str] = []
            computed_cues = list(project.cues)
            hl_count = 0
            if also_highlight:
                computed_cues, hl_count = highlight_cues(
                    computed_cues,
                    engine=engine,
                    target_field=target_field,
                    source_language=project.source_language,
                    llm_model=llm_model,
                    max_per_cue=2,
                    progress_cb=lambda pct, msg: on_prog(pct * 0.45, msg),
                    warnings_out=warnings,
                )

            base_pct = 0.48 if also_highlight else 0.05
            span_pct = 0.50 if also_highlight else 0.90
            generated = generate_variety_callouts(
                computed_cues,
                engine=engine,
                target_field=target_field,
                source_language=project.source_language,
                llm_model=llm_model,
                media_info=project.media_info,
                max_callouts=max_callouts,
                progress_cb=lambda pct, msg: on_prog(base_pct + pct * span_pct, msg),
                warnings_out=warnings,
            )

            actual_added = {"count": len(generated)}

            def _apply_meta(latest: Project) -> None:
                kept_count = (
                    sum(1 for ov in latest.text_overlays if not ov.id.startswith("ov_ai_"))
                    if replace_existing_ai
                    else len(latest.text_overlays)
                )
                latest.text_overlays = merge_variety_overlays(
                    latest.text_overlays,
                    generated,
                    replace_existing_ai=replace_existing_ai,
                )
                actual_added["count"] = max(0, len(latest.text_overlays) - kept_count)
                if also_highlight:
                    latest.burn_in_options.emphasis_enabled = True

            hl_note = f" 並標記 {hl_count} 句重點詞" if (also_highlight and hl_count) else ""
            warn_note = f" · ⚠️ {'；'.join(warnings)}" if warnings else ""
            return {
                "computed_cues": computed_cues,
                "updated_fields": {"highlights"} if also_highlight else set(),
                "apply_meta": _apply_meta,
                "done_message": f"AI 綜藝花字完成！已自動加入 {len(generated)} 個動態花字{hl_note}{warn_note}",
                "extra_payload": lambda latest: {
                    "generated_count": actual_added["count"],
                    "highlighted_count": hl_count,
                    "overlay_count": len(latest.text_overlays),
                    "warnings": warnings,
                },
            }

        self._run_cue_mutation_task(
            project_id=project_id,
            event_name="variety_progress",
            start_message="開始由本地 AI 分析全片爆點並生成綜藝動態花字...",
            fail_prefix="AI 綜藝花字生成失敗",
            compute_fn=_compute,
        )

    def _handle_burn_in(self, task: dict[str, Any]) -> None:
        job_id = task.get("job_id", "")
        if self._burn_store.is_cancelled(job_id):
            return
        project_id = task["project_id"]
        project = load_project(project_id)
        if not project:
            self._burn_store.remove_project_jobs(project_id)
            return
        options = BurnInOptions.model_validate(task["options"])
        output_filename = task["output_filename"]
        out_dir = project_dir(project_id) / "hardsubs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / output_filename

        tw, th = compute_target_resolution(
            project.media_info.width,
            project.media_info.height,
            options.output_resolution,
        )
        dims = f"{tw}×{th}" if tw and th else ""
        fps_label = format_effective_fps_label(project.media_info.fps, options.output_fps)
        default_rec = {
            "id": job_id,
            "project_id": project_id,
            "project_name": project.name,
            "filename": output_filename,
            "style": options.style.value,
            "resolution": options.output_resolution,
            "dimensions": dims,
            "fps": fps_label,
            "output_fps": options.output_fps,
            "status": "running",
            "progress": 0.0,
            "message": "",
            "size_bytes": 0,
            "created_at": utc_now_iso(),
        }

        rec = self._burn_store.update_record(job_id, default_rec, status="running", progress=0.02, message="準備燒錄硬字幕影片...")
        self.events.publish("burn_queue_update", rec)
        self.events.publish("burn_progress", {
            "job_id": job_id,
            "project_id": project_id,
            "status": "running",
            "progress": 0.02,
            "message": "準備燒錄硬字幕影片...",
        })
        try:
            def on_prog(pct: float, msg: str) -> None:
                r = self._burn_store.update_record(job_id, default_rec, status="running", progress=round(pct, 3), message=msg)
                self.events.publish("burn_queue_update", r)
                self.events.publish("burn_progress", {
                    "job_id": job_id,
                    "project_id": project_id,
                    "status": "running",
                    "progress": round(pct, 3),
                    "message": msg,
                })

            burn_in_hardsubs(
                Path(project.media_path),
                out_path,
                project.cues,
                project.media_info,
                options,
                progress_cb=on_prog,
                source_language=project.source_language,
                text_overlays=project.text_overlays,
            )
            size_bytes = out_path.stat().st_size
            entry = {
                "filename": output_filename,
                "style": options.style.value,
                "resolution": options.output_resolution,
                "dimensions": dims,
                "fps": fps_label,
                "output_fps": options.output_fps,
                "size_bytes": size_bytes,
                "created_at": utc_now_iso(),
            }
            def _record_output(latest: Project) -> None:
                latest.hardsub_outputs = [
                    x for x in latest.hardsub_outputs if x.get("filename") != output_filename
                ]
                latest.hardsub_outputs.insert(0, entry)

            updated = update_project_if_exists(project_id, _record_output)
            if not updated:
                out_path.unlink(missing_ok=True)
                self._burn_store.remove_project_jobs(project_id)
                return
            self._emit_project(updated)
            done_rec = self._burn_store.update_record(
                job_id,
                default_rec,
                status="completed",
                progress=1.0,
                message="燒錄完成",
                size_bytes=size_bytes,
                created_at=entry["created_at"],
            )
            self.events.publish("burn_queue_update", done_rec)
            self.events.publish("burn_progress", {
                "job_id": job_id,
                "project_id": project_id,
                "status": "completed",
                "progress": 1.0,
                "message": "硬字幕影片燒錄完成！",
                "output": entry,
            })
        except Exception as exc:
            err_rec = self._burn_store.update_record(job_id, default_rec, status="failed", progress=0.0, message=f"燒錄失敗：{exc}")
            self.events.publish("burn_queue_update", err_rec)
            self.events.publish("burn_progress", {
                "job_id": job_id,
                "project_id": project_id,
                "status": "failed",
                "progress": 0.0,
                "message": f"硬字幕燒錄失敗：{exc}",
                "error": str(exc),
            })
