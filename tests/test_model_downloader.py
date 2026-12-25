"""Tests for resumable Hugging Face model download manager (progress, pause, Range resume, auto-retry, cancel & APIs)."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config import DEFAULT_ASR_MODEL
from backend.model_downloader import (
    ModelDownloadManager,
    RepoFileEntry,
    RepoManifest,
    inspect_partial_bytes,
    normalize_hf_endpoint,
)


class _EventRecorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def publish(self, event_type: str, payload: dict) -> None:
        self.events.append((event_type, dict(payload)))


class _ChunkedStream(httpx.SyncByteStream):
    def __init__(
        self,
        payload: bytes,
        *,
        chunk_size: int = 16 * 1024,
        chunk_delay: float = 0.0,
        drop_after_bytes: int = 0,
    ) -> None:
        self._payload = payload
        self._chunk_size = chunk_size
        self._chunk_delay = chunk_delay
        self._drop_after_bytes = drop_after_bytes

    def __iter__(self):
        sent = 0
        for i in range(0, len(self._payload), self._chunk_size):
            chunk = self._payload[i : i + self._chunk_size]
            yield chunk
            sent += len(chunk)
            if self._drop_after_bytes > 0 and sent >= self._drop_after_bytes:
                raise httpx.ReadError("Simulated Hugging Face mid-stream disconnect")
            if self._chunk_delay > 0:
                time.sleep(self._chunk_delay)


def _make_mock_transport(
    files: dict[str, bytes],
    *,
    chunk_delay: float = 0.0,
    fail_first_n: int = 0,
    drop_after_bytes: int = 0,
):
    """In-memory httpx MockTransport supporting Range (206), chunk throttling, 503s, and mid-stream drops."""
    state = {
        "requests": [],
        "range_headers": [],
        "remaining_failures": fail_first_n,
        "drop_after_bytes": drop_after_bytes,
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.lstrip("/")
        state["requests"].append(name)
        if state["remaining_failures"] > 0:
            state["remaining_failures"] -= 1
            return httpx.Response(503, content=b"temporary hf outage")

        if name not in files:
            return httpx.Response(404)

        data = files[name]
        total = len(data)
        rng = request.headers.get("Range")
        state["range_headers"].append(rng)

        drop_limit = state["drop_after_bytes"]
        if drop_limit > 0:
            state["drop_after_bytes"] = 0

        if rng and rng.startswith("bytes="):
            start = int(rng.split("=", 1)[1].split("-", 1)[0])
            if start >= total:
                return httpx.Response(416)
            payload = data[start:]
            return httpx.Response(
                206,
                headers={
                    "Content-Range": f"bytes {start}-{total - 1}/{total}",
                    "Content-Length": str(len(payload)),
                },
                stream=_ChunkedStream(payload, chunk_delay=chunk_delay, drop_after_bytes=drop_limit),
            )

        return httpx.Response(
            200,
            headers={"Content-Length": str(total)},
            stream=_ChunkedStream(data, chunk_delay=chunk_delay, drop_after_bytes=drop_limit),
        )

    return httpx.MockTransport(_handler), state


def _make_manifest(files: dict[str, bytes], commit_sha: str = "abc123def456") -> RepoManifest:
    entries = [
        RepoFileEntry(
            rfilename=name,
            size=len(content),
            etag=hashlib.sha256(content).hexdigest(),
        )
        for name, content in files.items()
    ]
    return RepoManifest(commit_sha=commit_sha, files=entries)


def test_download_full_repo_builds_valid_hf_cache_and_emits_progress(tmp_path: Path):
    files = {
        "config.json": b'{"model_type": "qwen3_asr"}',
        "sub/weights.bin": b"HKSRT" * (80 * 1024),  # 400 KB
    }
    transport, _ = _make_mock_transport(files)
    manifest = _make_manifest(files)
    mgr = ModelDownloadManager(
        manifest_fetcher=lambda repo_id, ep: manifest,
        url_builder=lambda repo_id, sha, rfn, ep: f"https://mock.hf.test/{rfn}",
        retry_backoff=(0.01, 0.01),
        transport=transport,
    )
    rec = _EventRecorder()
    mgr.bind_event_hub(rec)

    snap_dir = Path(mgr.download_sync(DEFAULT_ASR_MODEL, cache_dir=tmp_path))
    assert snap_dir.is_dir()
    assert (snap_dir / "config.json").read_bytes() == files["config.json"]
    assert (snap_dir / "sub" / "weights.bin").read_bytes() == files["sub/weights.bin"]
    assert (snap_dir / "config.json").is_symlink()

    ref_main = tmp_path / f"models--{DEFAULT_ASR_MODEL.replace('/', '--')}" / "refs" / "main"
    assert ref_main.read_text(encoding="utf-8").strip() == "abc123def456"

    # Confirm huggingface_hub.scan_cache_dir natively recognizes our downloaded cache!
    from huggingface_hub import scan_cache_dir

    cache_info = scan_cache_dir(cache_dir=tmp_path)
    repo_ids = {r.repo_id for r in cache_info.repos}
    assert DEFAULT_ASR_MODEL in repo_ids

    statuses = [ev[1]["status"] for ev in rec.events if ev[0] == "model_download"]
    assert "downloading" in statuses
    assert statuses[-1] == "completed"
    assert rec.events[-1][1]["progress"] == 1.0


def test_download_pause_preserves_incomplete_and_resumes_via_http_range(tmp_path: Path):
    payload = bytes(range(256)) * 2048  # 512 KB
    files = {"model.safetensors": payload}
    transport, srv_state = _make_mock_transport(files, chunk_delay=0.02)
    manifest = _make_manifest(files)
    mgr = ModelDownloadManager(
        manifest_fetcher=lambda repo_id, ep: manifest,
        url_builder=lambda repo_id, sha, rfn, ep: f"https://mock.hf.test/{rfn}",
        retry_backoff=(0.01, 0.01),
        transport=transport,
    )
    mgr.start_download(DEFAULT_ASR_MODEL, cache_dir=tmp_path)

    # Wait until some bytes land on disk, then pause mid-stream
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if inspect_partial_bytes(DEFAULT_ASR_MODEL, cache_dir=tmp_path) >= 32 * 1024:
            break
        time.sleep(0.01)
    mgr.pause_download(DEFAULT_ASR_MODEL)

    # Wait for worker to enter paused state
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = mgr.get_status(DEFAULT_ASR_MODEL)
        if st and st["status"] == "paused":
            break
        time.sleep(0.01)

    st = mgr.get_status(DEFAULT_ASR_MODEL)
    assert st is not None and st["status"] == "paused"
    partial = inspect_partial_bytes(DEFAULT_ASR_MODEL, cache_dir=tmp_path)
    assert 0 < partial < len(payload)

    # Resume and verify HTTP Range header was sent and final bytes match 100%
    snap_dir = Path(mgr.download_sync(DEFAULT_ASR_MODEL, cache_dir=tmp_path))
    assert any(h and h.startswith("bytes=") for h in srv_state["range_headers"])
    assert (snap_dir / "model.safetensors").read_bytes() == payload
    assert inspect_partial_bytes(DEFAULT_ASR_MODEL, cache_dir=tmp_path) == 0


def test_download_auto_retries_on_503_and_midstream_drop(tmp_path: Path):
    payload = b"ABCD1234" * (32 * 1024)  # 256 KB
    files = {"weights.safetensors": payload}
    # Fail first request with 503, drop second request mid-stream after 64 KB, succeed on 3rd via Range!
    transport, srv_state = _make_mock_transport(files, fail_first_n=1, drop_after_bytes=64 * 1024)
    manifest = _make_manifest(files)
    mgr = ModelDownloadManager(
        manifest_fetcher=lambda repo_id, ep: manifest,
        url_builder=lambda repo_id, sha, rfn, ep: f"https://mock.hf.test/{rfn}",
        retry_backoff=(0.01, 0.01, 0.01),
        max_retries=3,
        transport=transport,
    )
    snap_dir = Path(mgr.download_sync(DEFAULT_ASR_MODEL, cache_dir=tmp_path))
    assert (snap_dir / "weights.safetensors").read_bytes() == payload
    assert len(srv_state["requests"]) >= 3
    assert any(h and h.startswith("bytes=") for h in srv_state["range_headers"])


def test_download_cancel_cleanup_removes_partial_blobs(tmp_path: Path):
    payload = b"Z" * (256 * 1024)
    files = {"chunk.bin": payload}
    transport, _ = _make_mock_transport(files, fail_first_n=10)
    manifest = _make_manifest(files)
    mgr = ModelDownloadManager(
        manifest_fetcher=lambda repo_id, ep: manifest,
        url_builder=lambda repo_id, sha, rfn, ep: f"https://mock.hf.test/{rfn}",
        retry_backoff=(0.01,),
        max_retries=1,
        transport=transport,
    )
    # Pre-seed an incomplete blob simulating a previously interrupted download
    blobs_dir = tmp_path / f"models--{DEFAULT_ASR_MODEL.replace('/', '--')}" / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    (blobs_dir / f"{manifest.files[0].etag}.incomplete").write_bytes(b"Z" * 12345)
    assert inspect_partial_bytes(DEFAULT_ASR_MODEL, cache_dir=tmp_path) == 12345

    res = mgr.cancel_download(DEFAULT_ASR_MODEL, cleanup_partial=True, cache_dir=tmp_path)
    assert res["cleaned_bytes"] == 12345
    assert inspect_partial_bytes(DEFAULT_ASR_MODEL, cache_dir=tmp_path) == 0


def test_hf_endpoint_validation_and_download_control_apis():
    assert normalize_hf_endpoint("") == ""
    assert normalize_hf_endpoint("https://hf-mirror.com/") == "https://hf-mirror.com"
    with pytest.raises(ValueError):
        normalize_hf_endpoint("http://huggingface.co")
    with pytest.raises(ValueError):
        normalize_hf_endpoint("https://127.0.0.1:8080")

    import backend.main as main_mod

    with TestClient(main_mod.app) as client:
        # Downloads snapshot endpoint
        r = client.get("/api/models/downloads")
        assert r.status_code == 200
        assert "downloads" in r.json()

        # Pause / resume / cancel reject unknown repos
        assert client.post("/api/models/download/pause?repo_id=evil/model").status_code == 400
        assert client.post("/api/models/download/resume?repo_id=evil/model").status_code == 400
        assert client.post("/api/models/download/cancel?repo_id=evil/model").status_code == 400

        # Valid pause when idle returns cleanly
        p = client.post(f"/api/models/download/pause?repo_id={DEFAULT_ASR_MODEL}")
        assert p.status_code == 200
        assert p.json()["status"] == "not_downloading"

        # Settings endpoint validates hf_endpoint
        cur_settings = client.get("/api/settings").json()
        bad = {**cur_settings, "hf_endpoint": "http://localhost:9999"}
        assert client.put("/api/settings", json=bad).status_code == 400
