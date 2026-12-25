"""Thread-safe live & persisted hardsub MP4 burn job registry and cleanup."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from .events import EventHub
from .media import compute_target_resolution, format_effective_fps_label
from .models import BurnInOptions, Project, utc_now_iso
from .storage import list_projects, load_project, project_dir, save_project


class BurnQueueStore:
    """Tracks queued/running/completed hardsub MP4 jobs and disk cleanup."""

    def __init__(self, events: EventHub, emit_project_cb: Callable[[Project], None]) -> None:
        self.events = events
        self._emit_project = emit_project_cb
        self._lock = threading.RLock()
        self._active_jobs: dict[str, dict[str, Any]] = {}
        self._cancelled_jobs: set[str] = set()

    def create_queued_job(
        self,
        project_id: str,
        options: BurnInOptions,
        output_filename: str,
    ) -> dict[str, Any]:
        proj = load_project(project_id)
        dims = ""
        fps_label = ""
        if proj and proj.media_info.width and proj.media_info.height:
            tw, th = compute_target_resolution(
                proj.media_info.width,
                proj.media_info.height,
                options.output_resolution,
            )
            dims = f"{tw}×{th}"
            fps_label = format_effective_fps_label(proj.media_info.fps, options.output_fps)
        job_id = f"burn_{uuid.uuid4().hex[:10]}"
        job_record: dict[str, Any] = {
            "id": job_id,
            "project_id": project_id,
            "project_name": proj.name if proj else project_id,
            "filename": output_filename,
            "style": options.style.value,
            "resolution": options.output_resolution,
            "dimensions": dims,
            "fps": fps_label,
            "output_fps": options.output_fps,
            "status": "queued",
            "progress": 0.0,
            "message": "排隊等候燒錄...",
            "size_bytes": 0,
            "created_at": utc_now_iso(),
        }
        with self._lock:
            self._active_jobs[job_id] = job_record
        self.events.publish("burn_queue_update", job_record)
        return job_record

    def is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return bool(job_id and job_id in self._cancelled_jobs)

    def update_record(
        self,
        job_id: str,
        defaults: Optional[dict[str, Any]] = None,
        **fields: Any,
    ) -> dict[str, Any]:
        with self._lock:
            rec = self._active_jobs.get(job_id)
            if rec is None:
                rec = dict(defaults or {"id": job_id})
                self._active_jobs[job_id] = rec
            rec.update(fields)
            return dict(rec)

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            self._cancelled_jobs.add(job_id)
            rec = self._active_jobs.get(job_id)
            if not rec:
                return False
            if rec["status"] == "queued":
                rec["status"] = "cancelled"
                rec["message"] = "已取消"
                self.events.publish("burn_queue_update", dict(rec))
                return True
            return False

    def list_jobs(self) -> list[dict[str, Any]]:
        """Return combined live (queued/running/failed) and persisted completed baked-in MP4 jobs."""
        items: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        with self._lock:
            for rec in self._active_jobs.values():
                if rec["status"] == "cancelled":
                    continue
                items.append(dict(rec))
                seen_keys.add((rec["project_id"], rec["filename"]))

        for proj in list_projects():
            hardsub_dir = project_dir(proj.id) / "hardsubs"
            for out in proj.hardsub_outputs or []:
                fname = out.get("filename")
                if not fname or (proj.id, fname) in seen_keys:
                    continue
                if not (hardsub_dir / Path(fname).name).exists():
                    continue
                items.append({
                    "id": f"done_{proj.id}_{fname}",
                    "project_id": proj.id,
                    "project_name": proj.name,
                    "filename": fname,
                    "style": out.get("style", "spoken"),
                    "resolution": out.get("resolution", "source"),
                    "dimensions": out.get("dimensions", ""),
                    "fps": out.get("fps", ""),
                    "output_fps": out.get("output_fps", "source"),
                    "status": "completed",
                    "progress": 1.0,
                    "message": "燒錄完成",
                    "size_bytes": out.get("size_bytes", 0),
                    "created_at": out.get("created_at", proj.updated_at),
                })

        status_rank = {"running": 0, "queued": 1, "completed": 2, "failed": 3}
        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        items.sort(key=lambda x: status_rank.get(x["status"], 9))
        return items

    def remove_record(self, project_id: str, filename: str) -> None:
        with self._lock:
            to_del = [
                jid
                for jid, rec in self._active_jobs.items()
                if rec["project_id"] == project_id and rec["filename"] == filename
            ]
            for jid in to_del:
                self._active_jobs.pop(jid, None)
        self.events.publish("burn_queue_removed", {"project_id": project_id, "filename": filename})

    def has_active_job(self, project_id: str, filename: str) -> bool:
        with self._lock:
            return any(
                rec["project_id"] == project_id
                and rec["filename"] == filename
                and rec.get("status") in ("queued", "running")
                for rec in self._active_jobs.values()
            )

    def remove_project_jobs(self, project_id: str) -> None:
        """Cancel and purge all queued/running/completed burn job records for a deleted project."""
        removed_files: list[str] = []
        with self._lock:
            to_del = [
                jid
                for jid, rec in self._active_jobs.items()
                if rec["project_id"] == project_id
            ]
            for jid in to_del:
                rec = self._active_jobs.pop(jid, None)
                self._cancelled_jobs.add(jid)
                if rec and rec.get("filename"):
                    removed_files.append(rec["filename"])
        for fname in removed_files:
            self.events.publish("burn_queue_removed", {"project_id": project_id, "filename": fname})

    def clear_completed(self) -> dict[str, int]:
        """Delete all completed/failed rendered hardsub MP4 files across projects without touching active jobs."""
        deleted_count = 0
        freed_bytes = 0

        with self._lock:
            active_files = {
                (rec["project_id"], rec["filename"])
                for rec in self._active_jobs.values()
                if rec.get("status") in ("queued", "running")
            }
            to_del = [
                jid
                for jid, rec in self._active_jobs.items()
                if rec.get("status") not in ("queued", "running")
            ]
            for jid in to_del:
                self._active_jobs.pop(jid, None)

        for proj in list_projects():
            hardsub_dir = project_dir(proj.id) / "hardsubs"
            kept_outputs = []
            changed = False

            for out in proj.hardsub_outputs or []:
                fname = Path(str(out.get("filename") or "")).name
                if not fname:
                    changed = True
                    continue
                if (proj.id, fname) in active_files:
                    kept_outputs.append(out)
                    continue
                target = hardsub_dir / fname
                if target.exists():
                    try:
                        freed_bytes += target.stat().st_size
                        target.unlink(missing_ok=True)
                    except Exception:
                        pass
                deleted_count += 1
                changed = True

            if hardsub_dir.exists():
                for f in hardsub_dir.glob("*.mp4"):
                    if (proj.id, f.name) in active_files:
                        continue
                    try:
                        freed_bytes += f.stat().st_size
                        f.unlink(missing_ok=True)
                        deleted_count += 1
                    except Exception:
                        pass

            if changed:
                proj.hardsub_outputs = kept_outputs
                save_project(proj)
                self._emit_project(proj)

        self.events.publish("burn_queue_cleared", {
            "deleted_count": deleted_count,
            "freed_bytes": freed_bytes,
        })
        return {"deleted_count": deleted_count, "freed_bytes": freed_bytes}
