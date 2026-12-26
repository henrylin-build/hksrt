"""Local Apple Silicon MLX ASR engines (Qwen3-ASR + ForcedAligner and MLX Whisper)."""

from __future__ import annotations

import sys
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .config import (
    DEFAULT_FORCED_ALIGNER_MODEL,
    get_asr_backend,
    get_asr_model_language,
    is_cantonese_only_model,
)
from .glossary import build_whisper_initial_prompt
from .model_downloader import ModelDownloadCancelledError, ModelDownloadPausedError
from .model_registry import download_hf_model as download_hf_model
from .model_registry import ensure_model_cached, get_cached_model_ids
from .model_registry import list_models_with_status as list_models_with_status
from .models import GlossaryData, SubtitleCue
from .segmentation import HALLUCINATION_EXACT as HALLUCINATION_EXACT
from .segmentation import HALLUCINATION_SUBSTRINGS as HALLUCINATION_SUBSTRINGS
from .segmentation import _is_hallucination as _is_hallucination
from .segmentation import _split_segment_by_punctuation as _split_segment_by_punctuation
from .segmentation import _split_segment_by_words as _split_segment_by_words
from .segmentation import _split_segment_by_words_with_timings as _split_segment_by_words_with_timings
from .segmentation import (
    reattach_punctuation_to_aligned_words,
    segments_to_cues,
)


def resolve_asr_model_for_language(model_id: str, source_language: str) -> str:
    """If audio is English and selected model is Cantonese-only, switch to a cached multilingual MLX model."""
    if source_language != "en" or not is_cantonese_only_model(model_id):
        return model_id
    cached = get_cached_model_ids()
    for candidate in (
        "mlx-community/Qwen3-ASR-1.7B-8bit",
        "mlx-community/whisper-large-v3-turbo",
        "mlx-community/whisper-large-v3-mlx",
    ):
        if candidate in cached:
            return candidate
    return "mlx-community/whisper-large-v3-turbo"


# --- Qwen3-ASR + Qwen3-ForcedAligner (Apple Silicon MLX via mlx-audio) ---

_QWEN_ASR_LOCK = threading.Lock()
_LOADED_QWEN_ASR_ID: Optional[str] = None
_LOADED_QWEN_ASR = None

_QWEN_ALIGNER_LOCK = threading.Lock()
_LOADED_QWEN_ALIGNER_ID: Optional[str] = None
_LOADED_QWEN_ALIGNER = None


def _clear_mlx_memory_cache() -> None:
    """Release cached MLX Metal buffers to keep Unified Memory healthy on 8GB/16GB Apple Silicon Macs."""
    import gc

    gc.collect()
    try:
        mx = sys.modules.get("mlx.core")
        if mx is None:
            return
        if hasattr(mx, "clear_cache"):
            mx.clear_cache()
        elif hasattr(mx, "metal") and hasattr(mx.metal, "clear_cache"):
            mx.metal.clear_cache()
    except Exception:
        pass


def _release_mlx_whisper_holder() -> bool:
    """Release mlx_whisper's module-level ModelHolder singleton if loaded."""
    whisper_mod = sys.modules.get("mlx_whisper.transcribe")
    if whisper_mod is not None:
        holder = getattr(whisper_mod, "ModelHolder", None)
        if holder is not None and (
            getattr(holder, "model", None) is not None
            or getattr(holder, "model_path", None) is not None
        ):
            holder.model = None
            holder.model_path = None
            return True
    return False


def unload_asr_models() -> None:
    """Release cached Qwen3-ASR, ForcedAligner, and MLX Whisper models before loading downstream local LLMs."""
    global _LOADED_QWEN_ASR_ID, _LOADED_QWEN_ASR, _LOADED_QWEN_ALIGNER_ID, _LOADED_QWEN_ALIGNER
    released = False
    with _QWEN_ASR_LOCK:
        if _LOADED_QWEN_ASR is not None:
            _LOADED_QWEN_ASR = None
            _LOADED_QWEN_ASR_ID = None
            released = True
    with _QWEN_ALIGNER_LOCK:
        if _LOADED_QWEN_ALIGNER is not None:
            _LOADED_QWEN_ALIGNER = None
            _LOADED_QWEN_ALIGNER_ID = None
            released = True
    if _release_mlx_whisper_holder():
        released = True
    if released:
        _clear_mlx_memory_cache()


def rescale_cue_timings(
    cues: list[SubtitleCue],
    factor: float,
    *,
    max_duration: Optional[float] = None,
) -> list[SubtitleCue]:
    """Multiply all cue and word timestamps by `factor` (used to restore original timings after atempo ASR)."""
    if not cues or factor <= 0 or abs(factor - 1.0) < 1e-6:
        return cues
    limit = float(max_duration) if (max_duration is not None and max_duration > 0) else None
    rescaled: list[SubtitleCue] = []
    for cue in cues:
        new_start = max(0.0, round(cue.start * factor, 3))
        new_end = max(new_start + 0.05, round(cue.end * factor, 3))
        if limit is not None:
            new_start = min(new_start, max(0.0, round(limit - 0.05, 3)))
            new_end = min(max(new_start + 0.05, new_end), round(limit, 3))
        new_words = []
        for w in cue.words:
            ws = max(0.0, round(w.start * factor, 3))
            we = max(ws, round(w.end * factor, 3))
            if limit is not None:
                ws = min(ws, round(limit, 3))
                we = min(max(ws, we), round(limit, 3))
            new_words.append(w.model_copy(update={"start": ws, "end": we}))
        rescaled.append(cue.model_copy(update={"start": new_start, "end": new_end, "words": new_words}))
    return rescaled


def _get_qwen3_asr_model(model_id: str):
    global _LOADED_QWEN_ASR_ID, _LOADED_QWEN_ASR
    with _QWEN_ASR_LOCK:
        if _LOADED_QWEN_ASR_ID == model_id and _LOADED_QWEN_ASR is not None:
            return _LOADED_QWEN_ASR
        ensure_model_cached(model_id)
        from mlx_audio.stt import load

        if _LOADED_QWEN_ASR is not None:
            _LOADED_QWEN_ASR = None
            _LOADED_QWEN_ASR_ID = None
            _clear_mlx_memory_cache()
        _LOADED_QWEN_ASR = load(model_id)
        _LOADED_QWEN_ASR_ID = model_id
        return _LOADED_QWEN_ASR


def _get_qwen3_aligner_model(model_id: str = DEFAULT_FORCED_ALIGNER_MODEL):
    global _LOADED_QWEN_ALIGNER_ID, _LOADED_QWEN_ALIGNER
    with _QWEN_ALIGNER_LOCK:
        if _LOADED_QWEN_ALIGNER_ID == model_id and _LOADED_QWEN_ALIGNER is not None:
            return _LOADED_QWEN_ALIGNER
        ensure_model_cached(model_id)
        from mlx_audio.stt import load

        if _LOADED_QWEN_ALIGNER is not None:
            _LOADED_QWEN_ALIGNER = None
            _LOADED_QWEN_ALIGNER_ID = None
            _clear_mlx_memory_cache()
        _LOADED_QWEN_ALIGNER = load(model_id)
        _LOADED_QWEN_ALIGNER_ID = model_id
        return _LOADED_QWEN_ALIGNER


def _load_wav_float32(wav_path: Path) -> tuple[np.ndarray, int]:
    """Read a 16-bit PCM mono WAV into normalized float32 numpy array."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, sr


def _extract_glossary_hotwords(glossary: GlossaryData) -> list[str]:
    words: list[str] = []
    seen: set[str] = set()
    for term in glossary.prompt_hints:
        t = term.strip()
        if t and t not in seen:
            seen.add(t)
            words.append(t)
    for rule in glossary.rules:
        t = rule.target.strip()
        if rule.enabled and t and t not in seen:
            seen.add(t)
            words.append(t)
    return words[:40]



def _transcribe_qwen3_asr(
    wav_path: Path,
    model_id: str,
    glossary: GlossaryData,
    *,
    source_language: str = "yue",
    target_style: str = "spoken",
    max_chars_per_line: int = 18,
    strip_trailing_punct: bool = True,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> list[SubtitleCue]:
    """Run local MLX Qwen3-ASR + Qwen3-ForcedAligner-0.6B word-level alignment."""
    cached = get_cached_model_ids()
    aligner_id = DEFAULT_FORCED_ALIGNER_MODEL
    lang_label = "英文" if source_language == "en" else "香港廣東話"

    if model_id not in cached and progress_cb:
        progress_cb(0.08, f"首次使用模型，正從 Hugging Face 下載 {model_id}（之後全離線使用）...")
    elif progress_cb:
        progress_cb(0.12, f"載入本地 {model_id} 進行{lang_label}語音辨識中...")

    asr_model = _get_qwen3_asr_model(model_id)
    audio_np, sr = _load_wav_float32(wav_path)
    total_dur = len(audio_np) / float(sr) if sr > 0 else 0.0

    qwen_lang = "English" if source_language == "en" else "Cantonese"
    hotwords = _extract_glossary_hotwords(glossary)
    sys_prompt = None
    if source_language == "yue":
        if target_style == "written":
            sys_prompt = "請以香港繁體中文書面語記錄廣東話語音，準確保留中英夾雜英文詞彙及香港專有名詞。"
        else:
            sys_prompt = "請以香港繁體中文地道廣東話口語（粵文，例如：佢哋、喺度、唔係、咁樣、啲嘢、冇問題）記錄，準確保留英文詞彙及香港專有名詞。"

    if progress_cb:
        progress_cb(0.25, f"Apple Silicon GPU 正在以 {model_id} 辨識{lang_label}語音...")

    # Chunk at <= 240s (4 minutes) so every chunk fits comfortably within ForcedAligner's 5-min window
    gen_kwargs: dict[str, Any] = {
        "language": qwen_lang,
        "chunk_duration": 240.0,
        "temperature": 0.0,
        "verbose": False,
    }
    if hotwords:
        gen_kwargs["hotwords"] = hotwords
    if sys_prompt:
        gen_kwargs["system_prompt"] = sys_prompt

    stt_out = asr_model.generate(audio_np, **gen_kwargs)

    raw_segments = getattr(stt_out, "segments", None) or []
    full_text = (getattr(stt_out, "text", None) or "").strip()
    if not raw_segments and full_text:
        raw_segments = [{"text": full_text, "start": 0.0, "end": max(0.5, total_dur)}]

    # Step 2: Word/character-level forced alignment with Qwen3-ForcedAligner-0.6B-8bit
    if aligner_id not in cached and progress_cb:
        progress_cb(0.55, f"首次使用詞級對齊，正下載 {aligner_id}（約 700MB，之後全離線）...")
    elif progress_cb:
        progress_cb(0.58, "載入 Qwen3-ForcedAligner 進行詞級精準時間對齊...")

    aligned_segments: list[dict[str, Any]] = []
    aligner = None
    try:
        aligner = _get_qwen3_aligner_model(aligner_id)
    except (ModelDownloadPausedError, ModelDownloadCancelledError):
        raise
    except Exception:
        aligner = None

    # ForcedAligner uses language="Chinese" for tokenize_chinese_mixed (handles HK Cantonese + English seamlessly)
    align_lang = "English" if source_language == "en" else "Chinese"

    for s_idx, seg in enumerate(raw_segments):
        seg_text = str(seg.get("text") or "").strip()
        if not seg_text:
            continue
        raw_start = seg.get("start")
        raw_end = seg.get("end")
        seg_start = max(0.0, float(raw_start if raw_start is not None else 0.0))
        seg_end = float(raw_end if raw_end is not None else total_dur)
        if seg_end <= seg_start:
            seg_end = max(seg_start + 0.5, total_dur)

        if progress_cb:
            pct = 0.62 + 0.25 * (s_idx / max(1, len(raw_segments)))
            progress_cb(pct, f"詞級時間軸對齊中 ({s_idx + 1}/{len(raw_segments)})...")

        words: list[dict[str, Any]] = []
        if aligner is not None and len(audio_np) > 0:
            try:
                i0 = max(0, int(round(seg_start * sr)))
                i1 = min(len(audio_np), int(round(seg_end * sr)))
                used_slice = i1 > i0 + 160
                chunk_audio = audio_np[i0:i1] if used_slice else audio_np
                align_res = aligner.generate(
                    audio=chunk_audio,
                    text=seg_text,
                    language=align_lang,
                )
                raw_items = [
                    {
                        "text": getattr(it, "text", ""),
                        "start_time": float(getattr(it, "start_time", 0.0)),
                        "end_time": float(getattr(it, "end_time", 0.0)),
                    }
                    for it in (align_res or [])
                ]
                words = reattach_punctuation_to_aligned_words(
                    seg_text,
                    raw_items,
                    time_offset=seg_start if used_slice else 0.0,
                )
            except Exception:
                words = []

        seg_dict: dict[str, Any] = {
            "start": seg_start,
            "end": seg_end,
            "text": seg_text,
        }
        if words:
            seg_dict["words"] = words
        aligned_segments.append(seg_dict)

    if progress_cb:
        progress_cb(
            0.90,
            "Qwen3-ASR 辨識及詞級對齊完成，正在標準化與智慧斷句...",
        )

    return segments_to_cues(
        aligned_segments,
        glossary,
        max_chars_per_line=max_chars_per_line,
        strip_trailing_punct=strip_trailing_punct,
        target_style=target_style,
        source_language=source_language,
    )


def transcribe_cantonese(
    wav_path: Path,
    model_id: str,
    glossary: GlossaryData,
    *,
    source_language: str = "yue",
    target_style: str = "spoken",
    max_chars_per_line: int = 18,
    strip_trailing_punct: bool = True,
    condition_on_previous_text: bool = False,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> list[SubtitleCue]:
    """Run local MLX transcription (Qwen3-ASR + ForcedAligner OR MLX Whisper) for HK Cantonese or English."""
    effective_model = resolve_asr_model_for_language(model_id, source_language)

    if get_asr_backend(effective_model) == "qwen3_asr":
        # Release any resident Whisper model before loading Qwen3-ASR to avoid pinning ~6GB in Metal RAM
        if _release_mlx_whisper_holder():
            _clear_mlx_memory_cache()
        return _transcribe_qwen3_asr(
            wav_path,
            effective_model,
            glossary,
            source_language=source_language,
            target_style=target_style,
            max_chars_per_line=max_chars_per_line,
            strip_trailing_punct=strip_trailing_punct,
            progress_cb=progress_cb,
        )

    # Release any resident Qwen3-ASR/Aligner weights before loading MLX Whisper
    global _LOADED_QWEN_ASR_ID, _LOADED_QWEN_ASR, _LOADED_QWEN_ALIGNER_ID, _LOADED_QWEN_ALIGNER
    qwen_released = False
    with _QWEN_ASR_LOCK:
        if _LOADED_QWEN_ASR is not None:
            _LOADED_QWEN_ASR = None
            _LOADED_QWEN_ASR_ID = None
            qwen_released = True
    with _QWEN_ALIGNER_LOCK:
        if _LOADED_QWEN_ALIGNER is not None:
            _LOADED_QWEN_ALIGNER = None
            _LOADED_QWEN_ALIGNER_ID = None
            qwen_released = True
    if qwen_released:
        _clear_mlx_memory_cache()

    import mlx_whisper

    cached = get_cached_model_ids()
    lang_label = "英文" if source_language == "en" else "香港廣東話"
    if effective_model not in cached and progress_cb:
        progress_cb(0.15, f"首次使用模型，正從 Hugging Face 下載 {effective_model}（之後全離線使用）...")
    elif progress_cb:
        progress_cb(0.25, f"載入本地模型 {effective_model} 並以 Apple Silicon GPU 辨識{lang_label}中...")

    ensure_model_cached(effective_model)

    lang = get_asr_model_language(effective_model, source_language=source_language)
    initial_prompt = build_whisper_initial_prompt(
        glossary,
        target_style=target_style,
        source_language=source_language,
    )

    # First attempt with word_timestamps=True for crisp cue boundaries; fallback if model lacks alignment heads
    transcribe_kwargs: dict[str, Any] = {
        "path_or_hf_repo": effective_model,
        "language": lang,
        "task": "transcribe",
        "initial_prompt": initial_prompt,
        "condition_on_previous_text": condition_on_previous_text,
        "no_speech_threshold": 0.6,
        "compression_ratio_threshold": 2.4,
        "word_timestamps": True,
        "verbose": False,
    }
    try:
        result = mlx_whisper.transcribe(str(wav_path), **transcribe_kwargs)
    except Exception:
        transcribe_kwargs["word_timestamps"] = False
        result = mlx_whisper.transcribe(str(wav_path), **transcribe_kwargs)

    if progress_cb:
        progress_cb(
            0.85,
            "英文語音辨識完成，正在進行斷句及詞庫標準化..."
            if source_language == "en"
            else "語音辨識完成，正在進行香港繁體標準化及斷句校對...",
        )

    segments = result.get("segments") or []
    if not segments and result.get("text"):
        segments = [{"start": 0.0, "end": 5.0, "text": result["text"]}]

    cues = segments_to_cues(
        segments,
        glossary,
        max_chars_per_line=max_chars_per_line,
        strip_trailing_punct=strip_trailing_punct,
        target_style=target_style,
        source_language=source_language,
    )
    return cues
