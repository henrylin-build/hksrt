"""Shared router singletons, path/header helpers, and Range-aware file streaming."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

from ..events import EventHub
from ..models import Project
from ..queue_manager import BatchQueueManager
from ..storage import load_project

event_hub = EventHub()
queue_manager = BatchQueueManager(event_hub)


def get_project_or_404(project_id: str) -> Project:
    proj = load_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="找不到此項目")
    return proj


def safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip()
    return cleaned or "video"


def content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "'")
    utf8_encoded = quote(filename)
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'


def stream_file_with_range(
    file_path: Path,
    request: Request,
    content_type: str,
    *,
    allow_full_open_range: bool = False,
):
    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")

    if not range_header:
        return FileResponse(file_path, media_type=content_type, headers={"Accept-Ranges": "bytes"})

    m = re.match(r"bytes=(\d+)-(\d*)", range_header)
    if not m:
        return FileResponse(file_path, media_type=content_type, headers={"Accept-Ranges": "bytes"})

    start = int(m.group(1))
    if m.group(2):
        end = int(m.group(2))
    elif allow_full_open_range:
        end = file_size - 1
    else:
        end = min(start + 2 * 1024 * 1024 - 1, file_size - 1)
    end = min(end, file_size - 1)
    if start >= file_size or end < start:
        raise HTTPException(status_code=416, detail="Range Not Satisfiable")

    chunk_len = end - start + 1

    def _iter_file():
        with file_path.open("rb") as f:
            f.seek(start)
            remaining = chunk_len
            while remaining > 0:
                buf = f.read(min(65536, remaining))
                if not buf:
                    break
                remaining -= len(buf)
                yield buf

    return StreamingResponse(
        _iter_file(),
        status_code=206,
        media_type=content_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(chunk_len),
        },
    )
