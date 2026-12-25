"""Resumable Hugging Face model download manager with byte-level SSE progress, pause/resume, and auto-retry."""

from __future__ import annotations

import hashlib
import logging
import os
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx

from .config import ALIGNER_MODELS, ASR_MODELS, LLM_MODELS, get_allowed_model_ids

logger = logging.getLogger(__name__)

CHUNK_SIZE = 256 * 1024  # 256 KB per read for responsive pause/cancel (<0.2s)
MAX_RETRIES = 3  # up to 3 automatic retries (4 total attempts)
RETRY_BACKOFF_SECONDS = (2.0, 5.0, 10.0)
PROGRESS_EMIT_INTERVAL = 0.25  # seconds between SSE ticks

DEFAULT_HF_ENDPOINT = "https://huggingface.co"
HF_MIRROR_PRESETS = {
    "": "官方主站 (huggingface.co)",
    "https://hf-mirror.com": "鏡像加速站 (hf-mirror.com)",
}


class ModelDownloadPausedError(RuntimeError):
    """Raised when an active model download is paused by the user."""


class ModelDownloadCancelledError(RuntimeError):
    """Raised when an active model download is cancelled by the user."""


def normalize_hf_endpoint(raw: Optional[str]) -> str:
    """Validate and normalize an optional Hugging Face endpoint URL."""
    val = (raw or "").strip().rstrip("/")
    if not val:
        return ""
    parsed = urlparse(val)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("下載節點必須為有效的 https:// 網址（或留空使用官方主站）")
    host = (parsed.hostname or "").lower()
    if not host or host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127.") or host.startswith("10.") or host.startswith("192.168."):
        raise ValueError("不允許使用本機或內網位址作為下載節點")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def _model_display_name(repo_id: str) -> str:
    for group in (ASR_MODELS, ALIGNER_MODELS, LLM_MODELS):
        for item in group:
            if item.get("id") == repo_id:
                return str(item.get("name") or repo_id)
    return repo_id


def _format_bytes(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def _format_eta(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return ""
    if seconds < 60:
        return f"{seconds} 秒"
    mins, secs = divmod(seconds, 60)
    if mins < 60:
        return f"{mins} 分 {secs:02d} 秒"
    hrs, mins = divmod(mins, 60)
    return f"{hrs} 小時 {mins:02d} 分"


def _build_ssl_context() -> ssl.SSLContext | bool:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return True


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError, OSError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in {408, 425, 429, 500, 502, 503, 504}
    return False


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "連線 Hugging Face 逾時（網絡較慢或不穩）"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return "Hugging Face 暫時限速 (429)，請稍候重試或切換鏡像站"
        if code >= 500:
            return f"Hugging Face 伺服器暫時異常 ({code})，請重試"
        return f"伺服器回應錯誤 (HTTP {code})"
    if isinstance(exc, httpx.TransportError):
        return f"網絡連線中斷：{exc}"
    return str(exc) or exc.__class__.__name__


@dataclass
class RepoFileEntry:
    rfilename: str
    size: int
    etag: str


@dataclass
class RepoManifest:
    commit_sha: str
    files: list[RepoFileEntry]


def _default_fetch_manifest(repo_id: str, endpoint: str) -> RepoManifest:
    """Query Hugging Face Hub API for commit hash and file sizes/etags."""
    from huggingface_hub import HfApi

    api = HfApi(endpoint=endpoint or DEFAULT_HF_ENDPOINT)
    info = api.repo_info(repo_id=repo_id, revision="main", files_metadata=True)
    commit_sha = str(getattr(info, "sha", "") or "main")
    files: list[RepoFileEntry] = []
    for sib in getattr(info, "siblings", None) or []:
        rfilename = str(getattr(sib, "rfilename", "") or "")
        if not rfilename:
            continue
        p = Path(rfilename)
        if p.is_absolute() or ".." in p.parts:
            continue
        lfs = getattr(sib, "lfs", None)
        lfs_sha = ""
        lfs_size = 0
        if isinstance(lfs, dict):
            lfs_sha = str(lfs.get("sha256") or "")
            lfs_size = int(lfs.get("size") or 0)
        elif lfs is not None:
            lfs_sha = str(getattr(lfs, "sha256", "") or "")
            lfs_size = int(getattr(lfs, "size", 0) or 0)
        size = int(getattr(sib, "size", 0) or lfs_size or 0)
        blob_id = str(getattr(sib, "blob_id", "") or "")
        etag = lfs_sha or blob_id or hashlib.sha256(rfilename.encode("utf-8")).hexdigest()
        files.append(RepoFileEntry(rfilename=rfilename, size=size, etag=etag))
    if not files:
        raise RuntimeError(f"無法取得模型 {repo_id} 嘅檔案清單")
    return RepoManifest(commit_sha=commit_sha, files=files)


def _build_resolve_url(repo_id: str, commit_sha: str, rfilename: str, endpoint: str) -> str:
    base = (endpoint or DEFAULT_HF_ENDPOINT).rstrip("/")
    encoded_path = "/".join(quote(part, safe="") for part in rfilename.split("/"))
    return f"{base}/{repo_id}/resolve/{commit_sha}/{encoded_path}"


def _create_relative_symlink(blob_path: Path, snap_file: Path) -> None:
    snap_file.parent.mkdir(parents=True, exist_ok=True)
    rel_target = os.path.relpath(blob_path, snap_file.parent)
    tmp_link = snap_file.parent / f".{snap_file.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        if tmp_link.exists() or tmp_link.is_symlink():
            tmp_link.unlink()
        os.symlink(rel_target, tmp_link)
        os.replace(tmp_link, snap_file)
    except OSError:
        if tmp_link.exists() or tmp_link.is_symlink():
            try:
                tmp_link.unlink()
            except OSError:
                pass
        raise


def _write_ref_atomic(ref_path: Path, commit_sha: str) -> None:
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = ref_path.parent / f".{ref_path.name}.tmp.{os.getpid()}"
    tmp.write_text(commit_sha, encoding="utf-8")
    os.replace(tmp, ref_path)


class _RepoTask:
    def __init__(self, repo_id: str) -> None:
        self.repo_id = repo_id
        self.name = _model_display_name(repo_id)
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.done_event = threading.Event()
        self.done_event.set()
        self.thread: Optional[threading.Thread] = None
        self.snapshot_dir: Optional[str] = None
        self.last_error: Optional[Exception] = None
        self.state: dict[str, Any] = {
            "repo_id": repo_id,
            "name": self.name,
            "status": "idle",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "downloaded_str": "0 B",
            "total_str": "",
            "progress": 0.0,
            "speed_bps": 0.0,
            "speed_str": "",
            "eta_seconds": None,
            "eta_str": "",
            "current_file": "",
            "completed_files": 0,
            "total_files": 0,
            "attempt": 1,
            "max_retries": MAX_RETRIES,
            "message": "",
            "error": None,
            "updated_at": time.time(),
        }


class ModelDownloadManager:
    """Coordinates resumable Hugging Face downloads with pause/resume/cancel/retry and SSE events."""

    def __init__(
        self,
        *,
        manifest_fetcher: Optional[Callable[[str, str], RepoManifest]] = None,
        url_builder: Optional[Callable[[str, str, str, str], str]] = None,
        retry_backoff: tuple[float, ...] = RETRY_BACKOFF_SECONDS,
        max_retries: int = MAX_RETRIES,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, _RepoTask] = {}
        self._event_hub: Any = None
        self._manifest_fetcher = manifest_fetcher or _default_fetch_manifest
        self._url_builder = url_builder or _build_resolve_url
        self._retry_backoff = retry_backoff
        self._max_retries = max_retries
        self._transport = transport

    def bind_event_hub(self, event_hub: Any) -> None:
        self._event_hub = event_hub

    def _emit(self, payload: dict[str, Any]) -> None:
        hub = self._event_hub
        if hub is not None:
            try:
                hub.publish("model_download", dict(payload))
            except Exception:
                logger.exception("Failed to publish model_download SSE event")

    def _get_or_create_task(self, repo_id: str) -> _RepoTask:
        task = self._tasks.get(repo_id)
        if task is None:
            task = _RepoTask(repo_id)
            self._tasks[repo_id] = task
        return task

    def _update_state(self, task: _RepoTask, *, emit: bool = True, **updates: Any) -> dict[str, Any]:
        with self._lock:
            task.state.update(updates)
            dl = int(task.state.get("downloaded_bytes") or 0)
            tot = int(task.state.get("total_bytes") or 0)
            spd = float(task.state.get("speed_bps") or 0.0)
            eta = task.state.get("eta_seconds")
            task.state["downloaded_str"] = _format_bytes(dl)
            task.state["total_str"] = _format_bytes(tot) if tot > 0 else ""
            task.state["progress"] = (
                1.0
                if task.state.get("status") == "completed"
                else (round(min(0.999, dl / tot), 4) if tot > 0 else 0.0)
            )
            task.state["speed_str"] = f"{_format_bytes(int(spd))}/s" if spd >= 1024 else ""
            task.state["eta_str"] = _format_eta(eta) if isinstance(eta, int) else ""
            task.state["updated_at"] = time.time()
            snap = dict(task.state)
        if emit:
            self._emit(snap)
        return snap

    def is_active(self, repo_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(repo_id)
            return bool(task and task.state.get("status") == "downloading")

    def active_repo_ids(self) -> set[str]:
        with self._lock:
            return {
                rid
                for rid, task in self._tasks.items()
                if task.state.get("status") == "downloading"
            }

    def get_status(self, repo_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(repo_id)
            return dict(task.state) if task else None

    def get_all_statuses(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                rid: dict(task.state)
                for rid, task in self._tasks.items()
                if task.state.get("status") not in (None, "idle")
            }

    def clear_state(self, repo_id: str) -> None:
        with self._lock:
            task = self._tasks.get(repo_id)
            if task and task.state.get("status") != "downloading":
                self._tasks.pop(repo_id, None)

    def _resolve_endpoint(self, explicit_endpoint: Optional[str]) -> str:
        if explicit_endpoint is not None:
            return normalize_hf_endpoint(explicit_endpoint)
        env_ep = os.environ.get("HF_ENDPOINT", "").strip()
        if env_ep:
            return env_ep.rstrip("/")
        try:
            from .storage import load_settings

            saved = (load_settings().hf_endpoint or "").strip()
            if saved:
                return normalize_hf_endpoint(saved)
        except Exception:
            pass
        return ""

    def start_download(
        self,
        repo_id: str,
        *,
        endpoint: Optional[str] = None,
        cache_dir: Optional[Path] = None,
    ) -> dict[str, Any]:
        if repo_id not in get_allowed_model_ids():
            raise ValueError(f"不支援下載未在內置清單內嘅模型：{repo_id}")

        resolved_endpoint = self._resolve_endpoint(endpoint)
        with self._lock:
            task = self._get_or_create_task(repo_id)
            if task.state.get("status") == "downloading" and task.thread and task.thread.is_alive():
                return {"status": "already_downloading", "repo_id": repo_id, "download": dict(task.state)}
            task.pause_event.clear()
            task.cancel_event.clear()
            task.done_event.clear()
            task.last_error = None
            task.snapshot_dir = None
            task.state.update({
                "status": "downloading",
                "error": None,
                "speed_bps": 0.0,
                "eta_seconds": None,
                "attempt": 1,
                "max_retries": self._max_retries,
                "message": f"正在連線至下載節點並檢查 {task.name} 檔案清單...",
            })
            snap = dict(task.state)
            worker = threading.Thread(
                target=self._run_download,
                args=(task, resolved_endpoint, cache_dir),
                name=f"hksrt-dl-{repo_id.split('/')[-1]}",
                daemon=True,
            )
            task.thread = worker

        self._emit(snap)
        worker.start()
        return {"status": "started", "repo_id": repo_id, "download": snap}

    def download_sync(
        self,
        repo_id: str,
        *,
        endpoint: Optional[str] = None,
        cache_dir: Optional[Path] = None,
        on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> str:
        """Start/join a resumable download and block until completed, paused, cancelled, or failed."""
        self.start_download(repo_id, endpoint=endpoint, cache_dir=cache_dir)
        with self._lock:
            task = self._tasks[repo_id]

        last_ts = 0.0
        while not task.done_event.wait(timeout=0.25):
            if on_progress is not None:
                snap = self.get_status(repo_id)
                if snap and float(snap.get("updated_at") or 0) != last_ts:
                    last_ts = float(snap.get("updated_at") or 0)
                    on_progress(snap)

        final_snap = self.get_status(repo_id) or {}
        if on_progress is not None and final_snap:
            on_progress(final_snap)

        status = final_snap.get("status")
        if status == "completed" and task.snapshot_dir:
            return task.snapshot_dir
        if status == "paused":
            raise ModelDownloadPausedError(
                f"模型 {task.name} 下載已暫停（已保留 {final_snap.get('downloaded_str', '0 B')}，隨時可繼續續傳）"
            )
        if status == "cancelled":
            raise ModelDownloadCancelledError(f"模型 {task.name} 下載已取消")
        if task.last_error is not None:
            raise RuntimeError(str(final_snap.get("error") or task.last_error)) from task.last_error
        raise RuntimeError(str(final_snap.get("error") or f"模型 {repo_id} 下載失敗"))

    def pause_download(self, repo_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(repo_id)
            if not task or task.state.get("status") != "downloading":
                return {
                    "status": "not_downloading",
                    "repo_id": repo_id,
                    "download": dict(task.state) if task else None,
                }
            task.pause_event.set()
            snap = dict(task.state)
        return {"status": "pausing", "repo_id": repo_id, "download": snap}

    def cancel_download(self, repo_id: str, *, cleanup_partial: bool = False, cache_dir: Optional[Path] = None) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(repo_id)
            was_running = bool(task and task.state.get("status") == "downloading")
            if task:
                task.cancel_event.set()
                task.pause_event.set()
                worker = task.thread
            else:
                worker = None

        if was_running and worker and worker.is_alive():
            worker.join(timeout=5.0)

        cleaned_bytes = 0
        if cleanup_partial:
            cleaned_bytes = cleanup_incomplete_files(repo_id, cache_dir=cache_dir)

        with self._lock:
            task = self._tasks.get(repo_id)
            if task and not was_running:
                task.state.update({
                    "status": "cancelled",
                    "speed_bps": 0.0,
                    "eta_seconds": None,
                    "message": "已取消下載" + (f"並清除 {_format_bytes(cleaned_bytes)} 暫存" if cleaned_bytes else ""),
                })
                if cleanup_partial:
                    task.state["downloaded_bytes"] = 0
                    task.state["downloaded_str"] = "0 B"
                    task.state["progress"] = 0.0
                snap = dict(task.state)
            elif task:
                snap = dict(task.state)
            else:
                snap = None

        if snap and not was_running:
            self._emit(snap)
        return {
            "status": "cancelled",
            "repo_id": repo_id,
            "cleaned_bytes": cleaned_bytes,
            "cleaned_size": _format_bytes(cleaned_bytes),
            "download": snap,
        }

    def _sleep_interruptible(self, task: _RepoTask, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if task.cancel_event.is_set():
                raise ModelDownloadCancelledError()
            if task.pause_event.is_set():
                raise ModelDownloadPausedError()
            time.sleep(min(0.15, max(0.0, end - time.monotonic())))

    def _run_download(self, task: _RepoTask, endpoint: str, cache_dir: Optional[Path]) -> None:
        from .model_registry import get_hf_cache_dir

        base_cache = cache_dir or get_hf_cache_dir()
        repo_dir = base_cache / f"models--{task.repo_id.replace('/', '--')}"
        blobs_dir = repo_dir / "blobs"
        refs_dir = repo_dir / "refs"
        blobs_dir.mkdir(parents=True, exist_ok=True)
        refs_dir.mkdir(parents=True, exist_ok=True)

        try:
            manifest = self._fetch_manifest_with_retry(task, endpoint)
            snapshot_dir = repo_dir / "snapshots" / manifest.commit_sha
            snapshot_dir.mkdir(parents=True, exist_ok=True)

            total_bytes = sum(max(0, f.size) for f in manifest.files)
            total_files = len(manifest.files)

            # Calculate already-downloaded bytes (both completed blobs and resumable .incomplete files)
            def _scan_existing() -> tuple[int, int]:
                done_bytes = 0
                done_files = 0
                for entry in manifest.files:
                    bp = blobs_dir / entry.etag
                    ip = blobs_dir / f"{entry.etag}.incomplete"
                    if bp.is_file() and (entry.size <= 0 or bp.stat().st_size == entry.size):
                        done_bytes += bp.stat().st_size
                        done_files += 1
                    elif ip.is_file():
                        done_bytes += min(ip.stat().st_size, entry.size) if entry.size > 0 else ip.stat().st_size
                return done_bytes, done_files

            initial_bytes, initial_files = _scan_existing()
            self._update_state(
                task,
                downloaded_bytes=initial_bytes,
                total_bytes=total_bytes,
                completed_files=initial_files,
                total_files=total_files,
                message=(
                    f"正在續傳 {task.name}（已保留 {_format_bytes(initial_bytes)}）..."
                    if initial_bytes > 0
                    else f"開始下載 {task.name}（共 {total_files} 個檔案，{_format_bytes(total_bytes)}）..."
                ),
            )

            ssl_ctx = _build_ssl_context()
            timeout = httpx.Timeout(connect=20.0, read=45.0, write=30.0, pool=20.0)
            headers = {"User-Agent": "HKSRT/1.0 (+https://github.com/henrylin-build/hksrt)"}
            hf_token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
            if hf_token:
                headers["Authorization"] = f"Bearer {hf_token}"

            ewma_speed = 0.0
            last_emit_ts = time.monotonic()
            window_bytes = 0
            window_start = time.monotonic()
            downloaded_so_far = initial_bytes
            completed_files = 0

            client_kwargs: dict[str, Any] = {
                "follow_redirects": True,
                "timeout": timeout,
                "verify": ssl_ctx,
                "headers": headers,
            }
            if self._transport is not None:
                client_kwargs["transport"] = self._transport

            with httpx.Client(**client_kwargs) as client:
                for entry in manifest.files:
                    if task.cancel_event.is_set():
                        raise ModelDownloadCancelledError()
                    if task.pause_event.is_set():
                        raise ModelDownloadPausedError()

                    blob_path = blobs_dir / entry.etag
                    incomplete_path = blobs_dir / f"{entry.etag}.incomplete"
                    snap_file = snapshot_dir / entry.rfilename

                    # Already complete blob on disk -> ensure symlink & skip network
                    if blob_path.is_file() and (entry.size <= 0 or blob_path.stat().st_size == entry.size):
                        _create_relative_symlink(blob_path, snap_file)
                        completed_files += 1
                        continue

                    # Zero-byte file -> create empty blob directly
                    if entry.size == 0 and not incomplete_path.exists():
                        blob_path.write_bytes(b"")
                        _create_relative_symlink(blob_path, snap_file)
                        completed_files += 1
                        continue

                    url = self._url_builder(task.repo_id, manifest.commit_sha, entry.rfilename, endpoint)

                    def _on_chunk(
                        delta: int,
                        *,
                        _entry: RepoFileEntry = entry,
                        _tot: int = total_bytes,
                        _done_files: int = completed_files,
                    ) -> None:
                        nonlocal downloaded_so_far, window_bytes, window_start, ewma_speed, last_emit_ts
                        downloaded_so_far += delta
                        window_bytes += max(0, delta)
                        now = time.monotonic()
                        dt = now - window_start
                        if dt >= 0.4 and window_bytes > 0:
                            inst_speed = window_bytes / dt
                            ewma_speed = inst_speed if ewma_speed <= 0 else (0.35 * inst_speed + 0.65 * ewma_speed)
                            window_bytes = 0
                            window_start = now
                        if now - last_emit_ts >= PROGRESS_EMIT_INTERVAL:
                            last_emit_ts = now
                            remaining = max(0, _tot - downloaded_so_far)
                            eta = int(remaining / ewma_speed) if ewma_speed >= 1024 and remaining > 0 else None
                            pct = int(round((downloaded_so_far / _tot) * 100)) if _tot > 0 else 0
                            self._update_state(
                                task,
                                downloaded_bytes=downloaded_so_far,
                                total_bytes=_tot,
                                speed_bps=ewma_speed,
                                eta_seconds=eta,
                                current_file=_entry.rfilename,
                                completed_files=_done_files,
                                total_files=total_files,
                                message=(
                                    f"正在下載 {task.name} ({pct}%) · "
                                    f"{_format_bytes(downloaded_so_far)} / {_format_bytes(_tot)}"
                                ),
                            )

                    file_prev_partial = (
                        min(incomplete_path.stat().st_size, entry.size)
                        if incomplete_path.is_file() and entry.size > 0
                        else (incomplete_path.stat().st_size if incomplete_path.is_file() else 0)
                    )
                    self._download_single_file_with_retry(
                        task=task,
                        client=client,
                        url=url,
                        entry=entry,
                        incomplete_path=incomplete_path,
                        blob_path=blob_path,
                        on_delta=_on_chunk,
                        on_reset=lambda prev_size: _on_chunk(-prev_size),
                    )
                    # Reconcile exact byte count after file completion (in case entry.size was 0/unknown)
                    actual_size = blob_path.stat().st_size
                    if entry.size <= 0 and actual_size > file_prev_partial:
                        total_bytes += actual_size
                    _create_relative_symlink(blob_path, snap_file)
                    completed_files += 1
                    self._update_state(
                        task,
                        downloaded_bytes=max(downloaded_so_far, min(total_bytes, downloaded_so_far)),
                        total_bytes=total_bytes,
                        speed_bps=ewma_speed,
                        current_file=entry.rfilename,
                        completed_files=completed_files,
                        total_files=total_files,
                        message=f"已完成檔案 {completed_files}/{total_files} · {entry.rfilename}",
                    )

            _write_ref_atomic(refs_dir / "main", manifest.commit_sha)
            task.snapshot_dir = str(snapshot_dir)
            self._update_state(
                task,
                status="completed",
                downloaded_bytes=total_bytes,
                total_bytes=total_bytes,
                speed_bps=0.0,
                eta_seconds=0,
                current_file="",
                completed_files=total_files,
                total_files=total_files,
                error=None,
                message=f"模型 {task.name} 下載完成！",
            )
        except ModelDownloadCancelledError:
            self._update_state(
                task,
                status="cancelled",
                speed_bps=0.0,
                eta_seconds=None,
                error=None,
                message=f"已取消下載 {task.name}",
            )
        except ModelDownloadPausedError:
            cur_dl = int(task.state.get("downloaded_bytes") or 0)
            self._update_state(
                task,
                status="paused",
                speed_bps=0.0,
                eta_seconds=None,
                error=None,
                message=f"已暫停下載 {task.name}（已保留 {_format_bytes(cur_dl)}，隨時可按繼續續傳）",
            )
        except Exception as exc:
            task.last_error = exc
            friendly = _friendly_error(exc)
            logger.warning("Model download failed for %s: %s", task.repo_id, exc)
            self._update_state(
                task,
                status="failed",
                speed_bps=0.0,
                eta_seconds=None,
                error=friendly,
                message=f"下載失敗（已保留已下載進度，可按重試續傳）：{friendly}",
            )
        finally:
            task.done_event.set()

    def _fetch_manifest_with_retry(self, task: _RepoTask, endpoint: str) -> RepoManifest:
        last_exc: Optional[Exception] = None
        for attempt in range(1, self._max_retries + 2):
            if task.cancel_event.is_set():
                raise ModelDownloadCancelledError()
            if task.pause_event.is_set():
                raise ModelDownloadPausedError()
            try:
                return self._manifest_fetcher(task.repo_id, endpoint)
            except (ModelDownloadPausedError, ModelDownloadCancelledError):
                raise
            except Exception as exc:
                last_exc = exc
                if attempt > self._max_retries:
                    raise
                delay = self._retry_backoff[min(attempt - 1, len(self._retry_backoff) - 1)]
                self._update_state(
                    task,
                    attempt=attempt + 1,
                    speed_bps=0.0,
                    eta_seconds=None,
                    message=f"連線 Hugging Face 不穩（{_friendly_error(exc)}），{int(delay)} 秒後自動重試（第 {attempt}/{self._max_retries} 次）...",
                )
                self._sleep_interruptible(task, delay)
        assert last_exc is not None
        raise last_exc

    def _download_single_file_with_retry(
        self,
        *,
        task: _RepoTask,
        client: httpx.Client,
        url: str,
        entry: RepoFileEntry,
        incomplete_path: Path,
        blob_path: Path,
        on_delta: Callable[[int], None],
        on_reset: Callable[[int], None],
    ) -> None:
        last_exc: Optional[Exception] = None
        for attempt in range(1, self._max_retries + 2):
            if task.cancel_event.is_set():
                raise ModelDownloadCancelledError()
            if task.pause_event.is_set():
                raise ModelDownloadPausedError()

            existing = incomplete_path.stat().st_size if incomplete_path.is_file() else 0
            # Already fully downloaded into .incomplete previously
            if entry.size > 0 and existing == entry.size:
                os.replace(incomplete_path, blob_path)
                return
            if entry.size > 0 and existing > entry.size:
                incomplete_path.unlink(missing_ok=True)
                on_reset(existing)
                existing = 0

            req_headers: dict[str, str] = {}
            if existing > 0:
                req_headers["Range"] = f"bytes={existing}-"

            try:
                with client.stream("GET", url, headers=req_headers) as resp:
                    if resp.status_code == 416 and existing > 0:
                        if entry.size > 0 and existing == entry.size:
                            os.replace(incomplete_path, blob_path)
                            return
                        incomplete_path.unlink(missing_ok=True)
                        on_reset(existing)
                        existing = 0
                        raise httpx.TransportError("Range mismatch (416), retrying from byte 0")

                    resp.raise_for_status()

                    if existing > 0 and resp.status_code == 206:
                        mode = "ab"
                    else:
                        if existing > 0:
                            on_reset(existing)
                        mode = "wb"

                    with incomplete_path.open(mode) as fh:
                        for chunk in resp.iter_bytes():
                            if task.cancel_event.is_set():
                                fh.flush()
                                raise ModelDownloadCancelledError()
                            if task.pause_event.is_set():
                                fh.flush()
                                raise ModelDownloadPausedError()
                            if not chunk:
                                continue
                            fh.write(chunk)
                            on_delta(len(chunk))
                        fh.flush()

                final_size = incomplete_path.stat().st_size if incomplete_path.is_file() else 0
                if entry.size > 0 and final_size != entry.size:
                    raise httpx.TransportError(
                        f"檔案 {entry.rfilename} 傳輸未完整（{final_size}/{entry.size} bytes）"
                    )
                os.replace(incomplete_path, blob_path)
                return
            except (ModelDownloadPausedError, ModelDownloadCancelledError):
                raise
            except Exception as exc:
                last_exc = exc
                if not _is_retryable_error(exc) or attempt > self._max_retries:
                    raise
                delay = self._retry_backoff[min(attempt - 1, len(self._retry_backoff) - 1)]
                self._update_state(
                    task,
                    attempt=attempt + 1,
                    speed_bps=0.0,
                    eta_seconds=None,
                    current_file=entry.rfilename,
                    message=(
                        f"下載 {entry.rfilename} 中斷（{_friendly_error(exc)}），"
                        f"{int(delay)} 秒後斷點續傳重試（第 {attempt}/{self._max_retries} 次）..."
                    ),
                )
                self._sleep_interruptible(task, delay)

        assert last_exc is not None
        raise last_exc


def inspect_partial_bytes(repo_id: str, *, cache_dir: Optional[Path] = None) -> int:
    """Return total bytes stored on disk for a partially downloaded (not yet finalized) repo."""
    from .model_registry import get_hf_cache_dir

    base = cache_dir or get_hf_cache_dir()
    repo_dir = base / f"models--{repo_id.replace('/', '--')}"
    blobs_dir = repo_dir / "blobs"
    if not blobs_dir.is_dir():
        return 0
    ref_main = repo_dir / "refs" / "main"
    total = 0
    for item in blobs_dir.iterdir():
        try:
            if not item.is_file() or item.is_symlink():
                continue
            if item.name.endswith(".incomplete") or not ref_main.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def cleanup_incomplete_files(repo_id: str, *, cache_dir: Optional[Path] = None) -> int:
    """Remove `.incomplete` temp blobs (and unfinalized blobs if refs/main doesn't exist)."""
    from .model_registry import get_hf_cache_dir

    base = cache_dir or get_hf_cache_dir()
    repo_dir = base / f"models--{repo_id.replace('/', '--')}"
    blobs_dir = repo_dir / "blobs"
    if not blobs_dir.is_dir():
        return 0
    ref_main = repo_dir / "refs" / "main"
    freed = 0
    for item in list(blobs_dir.iterdir()):
        try:
            if not item.is_file():
                continue
            if item.name.endswith(".incomplete") or not ref_main.is_file():
                freed += item.stat().st_size
                item.unlink(missing_ok=True)
        except OSError:
            continue
    if not ref_main.is_file():
        # Clean empty leftover repo dir
        try:
            has_any_blob = any(blobs_dir.iterdir()) if blobs_dir.is_dir() else False
            if not has_any_blob:
                import shutil

                shutil.rmtree(repo_dir, ignore_errors=True)
        except OSError:
            pass
    return freed


download_manager = ModelDownloadManager()
