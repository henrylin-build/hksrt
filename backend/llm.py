"""Shared local Apple Silicon MLX LLM runner and JSON batch helpers.

Unifies model loading/caching, Qwen3 `<think>` stripping, chat template formatting,
JSON array extraction, and batched inference across `converter`, `proofreader`,
and `highlighter`.
"""

from __future__ import annotations

import gc
import json
import logging
import re
import sys
import threading
from collections.abc import Callable, Sequence
from typing import Any, Optional, TypeVar

from .config import DEFAULT_LLM_MODEL, get_allowed_model_ids
from .model_downloader import ModelDownloadCancelledError, ModelDownloadPausedError
from .model_registry import ensure_model_cached

logger = logging.getLogger(__name__)
T = TypeVar("T")

_LLM_LOCK = threading.Lock()
_LOADED_LLM_ID: Optional[str] = None
_LOADED_MODEL = None
_LOADED_TOKENIZER = None

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL)
_JSON_ARRAY_RE = re.compile(r"\[.*\]", flags=re.DOTALL)


def _clear_mlx_memory_cache() -> None:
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


def unload_mlx_llm() -> None:
    """Release cached MLX LLM weights & KV cache to reclaim Unified Memory before ASR."""
    global _LOADED_LLM_ID, _LOADED_MODEL, _LOADED_TOKENIZER
    released = False
    with _LLM_LOCK:
        if _LOADED_MODEL is not None or _LOADED_TOKENIZER is not None:
            _LOADED_MODEL = None
            _LOADED_TOKENIZER = None
            _LOADED_LLM_ID = None
            released = True
    if released:
        _clear_mlx_memory_cache()


def get_mlx_llm(model_id: Optional[str] = None):
    """Thread-safe singleton loader for local MLX LLMs (`mlx_lm.load`)."""
    resolved_id = model_id or DEFAULT_LLM_MODEL
    if resolved_id not in get_allowed_model_ids():
        raise ValueError(f"不支援的本地 AI 模型：{resolved_id}")
    global _LOADED_LLM_ID, _LOADED_MODEL, _LOADED_TOKENIZER
    with _LLM_LOCK:
        if _LOADED_LLM_ID == resolved_id and _LOADED_MODEL is not None:
            return _LOADED_MODEL, _LOADED_TOKENIZER
        ensure_model_cached(resolved_id)
        # Always free resident ASR/ForcedAligner/Whisper GPU weights before loading a local LLM
        from .asr import unload_asr_models

        unload_asr_models()
        from mlx_lm import load

        # Release previous model reference before loading another to protect Unified Memory
        if _LOADED_MODEL is not None or _LOADED_TOKENIZER is not None:
            _LOADED_MODEL = None
            _LOADED_TOKENIZER = None
            _LOADED_LLM_ID = None
            _clear_mlx_memory_cache()
        model, tokenizer = load(resolved_id)
        _LOADED_LLM_ID = resolved_id
        _LOADED_MODEL = model
        _LOADED_TOKENIZER = tokenizer
        return model, tokenizer


def strip_thinking_tags(raw: str) -> str:
    """Remove Qwen3 `<think>...</think>` reasoning blocks and surrounding whitespace."""
    return _THINK_TAG_RE.sub("", raw or "").strip()


def extract_json_list(raw: str, expected_len: int) -> Optional[list[Any]]:
    """Extract a JSON list of exact length `expected_len` from raw LLM output."""
    cleaned = strip_thinking_tags(raw)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list) and len(parsed) == expected_len:
            return parsed
    except Exception:
        pass
    m = _JSON_ARRAY_RE.search(cleaned)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, list) and len(parsed) == expected_len:
                return parsed
        except Exception:
            pass
    return None


def extract_json_string_list(raw: str, expected_len: int) -> Optional[list[str]]:
    """Extract a `list[str]` of exact length `expected_len` from raw LLM output."""
    parsed = extract_json_list(raw, expected_len)
    if parsed is None:
        return None
    return [str(x).strip() for x in parsed]


def extract_json_string_matrix(raw: str, expected_len: int) -> Optional[list[list[str]]]:
    """Extract a `list[list[str]]` of exact length `expected_len` from raw LLM output."""
    parsed = extract_json_list(raw, expected_len)
    if parsed is None:
        return None
    return [
        [str(x).strip() for x in row] if isinstance(row, list) else ([str(row).strip()] if row else [])
        for row in parsed
    ]


def apply_chat_template_safe(tokenizer: Any, messages: list[dict[str, str]]) -> str:
    """Format chat messages disabling Qwen3 thinking mode when supported by the tokenizer."""
    try:
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
    except TypeError:
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )


def _generate_text(model: Any, tokenizer: Any, prompt: str, max_tokens: int) -> str:
    from mlx_lm import generate

    return generate(
        model,
        tokenizer,
        prompt=prompt,
        max_tokens=max_tokens,
        verbose=False,
    )


def run_batched_llm_json(
    items: Sequence[str],
    *,
    model_id: Optional[str],
    system_prompt: str,
    build_user_prompt: Callable[[list[str], list[T]], str],
    batch_size: int,
    max_tokens_fn: Callable[[list[str]], int],
    parse_fn: Callable[[str, int], Optional[list[T]]],
    fallback_fn: Callable[[list[str]], list[T]],
    postprocess_fn: Optional[Callable[[list[str], list[T]], list[T]]] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    load_message: Optional[str] = None,
    batch_message_fn: Optional[Callable[[int, int], str]] = None,
    progress_range: tuple[float, float] = (0.10, 0.95),
    done_message: Optional[str] = None,
    on_fallback: Optional[Callable[[str], None]] = None,
) -> list[T]:
    """Run a batched local MLX LLM JSON workflow with unified loading, template, parsing & fallback."""
    if not items:
        return []

    resolved_model = model_id or DEFAULT_LLM_MODEL
    if progress_cb and load_message:
        progress_cb(max(0.05, progress_range[0] * 0.6), load_message)

    try:
        model, tokenizer = get_mlx_llm(resolved_model)
    except (ModelDownloadPausedError, ModelDownloadCancelledError):
        raise
    except Exception as exc:
        logger.warning("Local MLX LLM load failed (%s); falling back to rules.", exc)
        _clear_mlx_memory_cache()
        err_lower = str(exc).lower()
        if "insufficient memory" in err_lower or "outofmemory" in err_lower or "oom" in err_lower:
            reason = "本地 AI 載入時記憶體不足（GPU OOM），已自動改用規則處理（建議改用 Qwen3-4B 或 Qwen3-ASR 1.7B）"
        else:
            reason = f"本地 AI 載入失敗，已自動改用規則處理（{exc}）"
        if on_fallback:
            on_fallback(reason)
        out = fallback_fn(list(items))
        if progress_cb and done_message:
            progress_cb(1.0, done_message)
        return out
    total = len(items)
    results: list[T] = []
    p_start, p_end = progress_range
    p_span = max(0.01, p_end - p_start)

    for start in range(0, total, batch_size):
        batch = list(items[start : start + batch_size])
        end_idx = min(start + batch_size, total)
        if progress_cb and batch_message_fn:
            pct = p_start + p_span * (start / max(1, total))
            progress_cb(pct, batch_message_fn(end_idx, total))

        user_prompt = build_user_prompt(batch, results)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        prompt = apply_chat_template_safe(tokenizer, messages)
        fallback_reason: Optional[str] = None
        try:
            response = _generate_text(model, tokenizer, prompt, max_tokens_fn(batch))
            parsed = parse_fn(response, len(batch))
            if parsed is None:
                logger.warning("Local MLX LLM batch returned invalid JSON length; falling back to rules for batch.")
                fallback_reason = "本地 AI 輸出格式異常，部分批次已自動改用規則處理"
        except Exception as exc:
            logger.warning("Local MLX LLM batch inference failed (%s); falling back to rules for batch.", exc)
            _clear_mlx_memory_cache()
            err_lower = str(exc).lower()
            if "insufficient memory" in err_lower or "outofmemory" in err_lower or "oom" in err_lower:
                fallback_reason = (
                    "本地 AI 記憶體不足（GPU OOM），已自動改用規則處理（建議改用 Qwen3-4B 或 Qwen3-ASR 1.7B）"
                )
            else:
                fallback_reason = f"本地 AI 批次處理失敗，已自動改用規則處理（{exc}）"
            parsed = None
        if parsed is None:
            if on_fallback and fallback_reason:
                on_fallback(fallback_reason)
            batch_out = fallback_fn(batch)
        elif postprocess_fn is not None:
            batch_out = postprocess_fn(batch, parsed)
        else:
            batch_out = parsed
        results.extend(batch_out)

    if progress_cb and done_message:
        progress_cb(1.0, done_message)
    return results
