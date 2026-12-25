"""Local Hugging Face cache inspection, download, and safe cleanup helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Optional

from .config import ALIGNER_MODELS, ASR_MODELS, LLM_MODELS, get_allowed_model_ids
from .model_downloader import (
    HF_MIRROR_PRESETS,
    download_manager,
    inspect_partial_bytes,
)


def _unload_loaded_models() -> None:
    """Release any resident MLX ASR/LLM models before deleting cached weights on disk."""
    from .asr import unload_asr_models
    from .llm import unload_mlx_llm

    unload_asr_models()
    unload_mlx_llm()


def get_hf_cache_dir() -> Path:
    """Return the active Hugging Face Hub cache directory, honoring runtime env vars."""
    env_hub = os.environ.get("HF_HUB_CACHE")
    if env_hub:
        return Path(env_hub).expanduser()
    env_home = os.environ.get("HF_HOME")
    if env_home:
        return Path(env_home).expanduser() / "hub"
    try:
        from huggingface_hub.constants import HF_HUB_CACHE

        return Path(HF_HUB_CACHE).expanduser()
    except Exception:
        return Path.home() / ".cache" / "huggingface" / "hub"


def _format_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _repo_cache_dir(repo_id: str) -> Path:
    """Resolve the Hugging Face cache subdirectory for an allowlisted repo_id safely."""
    if repo_id not in get_allowed_model_ids():
        raise ValueError(f"不支援存取未在內置清單內嘅模型：{repo_id}")
    folder_name = f"models--{repo_id.replace('/', '--')}"
    base = get_hf_cache_dir().resolve()
    target = (base / folder_name).resolve()
    if target.parent != base:
        raise ValueError(f"模型快取路徑超出安全範圍：{repo_id}")
    return target


def get_cached_model_ids() -> dict[str, dict[str, Any]]:
    """Inspect local Hugging Face cache to report which models are completely downloaded."""
    cached: dict[str, dict[str, Any]] = {}
    try:
        from huggingface_hub import scan_cache_dir

        cache_dir = get_hf_cache_dir()
        if not cache_dir.exists():
            return cached
        info = scan_cache_dir(cache_dir=cache_dir)
        for repo in info.repos:
            repo_path = Path(repo.repo_path)
            ref_main = repo_path / "refs" / "main"
            has_revisions = bool(getattr(repo, "revisions", None))
            # Skip repos that only contain partial `.incomplete` blobs without a finalized snapshot
            if not ref_main.is_file() and not has_revisions:
                continue
            cached[repo.repo_id] = {
                "size_bytes": repo.size_on_disk,
                "size_str": repo.size_on_disk_str,
                "nb_files": repo.nb_files,
            }
    except Exception:
        pass
    return cached


def list_models_with_status() -> dict[str, Any]:
    cached = get_cached_model_ids()
    active_downloads = download_manager.get_all_statuses()
    seen_cached: dict[str, int] = {}

    def _enrich(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        enriched = []
        for m in items:
            rid = m["id"]
            c = cached.get(rid)
            if c is not None:
                seen_cached[rid] = int(c.get("size_bytes") or 0)
            partial_bytes = 0 if c is not None else inspect_partial_bytes(rid)
            dl_state = active_downloads.get(rid)
            if c is not None and dl_state and dl_state.get("status") != "downloading":
                dl_state = None
            enriched.append({
                **m,
                "cached": c is not None,
                "cached_size": c["size_str"] if c else None,
                "cached_bytes": int(c["size_bytes"]) if c else 0,
                "partial_bytes": partial_bytes,
                "partial_size": _format_size(partial_bytes) if partial_bytes > 0 else None,
                "download": dl_state,
            })
        return enriched

    asr_list = _enrich(ASR_MODELS)
    aligner_list = _enrich(ALIGNER_MODELS)
    llm_list = _enrich(LLM_MODELS)
    total_bytes = sum(seen_cached.values())
    return {
        "asr_models": asr_list,
        "aligner_models": aligner_list,
        "llm_models": llm_list,
        "downloads": active_downloads,
        "hf_endpoints": [
            {"value": url, "label": label} for url, label in HF_MIRROR_PRESETS.items()
        ],
        "storage": {
            "cache_dir": str(get_hf_cache_dir()),
            "cached_count": len(seen_cached),
            "total_bytes": total_bytes,
            "total_size": _format_size(total_bytes),
        },
    }


def download_hf_model(repo_id: str) -> str:
    """Download a Hugging Face model repository into local cache with resumable progress & retry."""
    return download_manager.download_sync(repo_id)


def ensure_model_cached(repo_id: str) -> None:
    """Download an allowlisted model via the resumable manager before MLX loads it, if not yet cached."""
    if repo_id not in get_allowed_model_ids():
        return
    if repo_id in get_cached_model_ids():
        return
    download_hf_model(repo_id)


def delete_cached_model(repo_id: str) -> dict[str, Any]:
    """Unload MLX memory and delete a single curated model from the local Hugging Face cache."""
    target = _repo_cache_dir(repo_id)
    if not target.exists():
        download_manager.clear_state(repo_id)
        return {
            "deleted": False,
            "repo_id": repo_id,
            "freed_bytes": 0,
            "freed_size": "0 B",
        }
    cached_info = get_cached_model_ids().get(repo_id)
    reported_bytes = int(cached_info.get("size_bytes") or 0) if cached_info else 0
    _unload_loaded_models()
    freed_bytes = max(reported_bytes, _dir_size_bytes(target))
    shutil.rmtree(target)
    download_manager.clear_state(repo_id)
    return {
        "deleted": True,
        "repo_id": repo_id,
        "freed_bytes": freed_bytes,
        "freed_size": _format_size(freed_bytes),
    }


def delete_all_cached_models(exclude_ids: Optional[set[str]] = None) -> dict[str, Any]:
    """Delete all curated HKSRT models from local Hugging Face cache (excluding active downloads)."""
    skip = exclude_ids or set()
    cached_map = get_cached_model_ids()
    _unload_loaded_models()
    deleted_ids: list[str] = []
    freed_bytes = 0
    for repo_id in sorted(get_allowed_model_ids()):
        if repo_id in skip:
            continue
        target = _repo_cache_dir(repo_id)
        if not target.exists():
            download_manager.clear_state(repo_id)
            continue
        reported = int((cached_map.get(repo_id) or {}).get("size_bytes") or 0)
        freed_bytes += max(reported, _dir_size_bytes(target))
        shutil.rmtree(target)
        download_manager.clear_state(repo_id)
        deleted_ids.append(repo_id)
    return {
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "freed_bytes": freed_bytes,
        "freed_size": _format_size(freed_bytes),
    }

