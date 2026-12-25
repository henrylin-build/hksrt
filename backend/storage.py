"""Atomic local JSON storage for projects, glossary, and app settings."""

from __future__ import annotations

import json
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Optional

from .config import (
    GLOSSARY_FILE,
    PRESETS_FILE,
    PROJECTS_DIR,
    SETTINGS_FILE,
    get_default_cjk_font_path,
    get_default_english_font_path,
)
from .models import (
    AppSettings,
    BurnInOptions,
    GlossaryData,
    GlossaryRule,
    Project,
    StyleMode,
    StylePreset,
    SubtitleCue,
    utc_now_iso,
)

_LOCK = threading.RLock()


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def default_glossary() -> GlossaryData:
    return GlossaryData(
        use_builtin_hk_fixes=True,
        prompt_hints=[
            "香港", "中環", "旺角", "銅鑼灣", "尖沙咀", "觀塘", "沙田", "荃灣",
            "將軍澳", "油麻地", "深水埗", "太古", "金鐘", "九龍", "新界",
            "港鐵", "八達通", "茶餐廳", "屋邨", "廣東話",
        ],
        rules=[
            GlossaryRule(
                id="sample_1",
                source="的土",
                target="的士",
                category="香港用語",
                enabled=True,
            ),
            GlossaryRule(
                id="sample_2",
                source="茶餐庁",
                target="茶餐廳",
                category="香港用語",
                enabled=True,
            ),
        ],
    )


def load_settings() -> AppSettings:
    with _LOCK:
        if not SETTINGS_FILE.exists():
            settings = AppSettings()
            save_settings(settings)
            return settings
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            return AppSettings.model_validate(raw)
        except Exception:
            settings = AppSettings()
            save_settings(settings)
            return settings


def save_settings(settings: AppSettings) -> AppSettings:
    with _LOCK:
        _atomic_write_json(SETTINGS_FILE, settings.model_dump(mode="json"))
        return settings


def load_glossary() -> GlossaryData:
    with _LOCK:
        if not GLOSSARY_FILE.exists():
            data = default_glossary()
            save_glossary(data)
            return data
        try:
            raw = json.loads(GLOSSARY_FILE.read_text(encoding="utf-8"))
            return GlossaryData.model_validate(raw)
        except Exception:
            data = default_glossary()
            save_glossary(data)
            return data


def save_glossary(data: GlossaryData) -> GlossaryData:
    with _LOCK:
        _atomic_write_json(GLOSSARY_FILE, data.model_dump(mode="json"))
        return data


_SAFE_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$")


def validate_project_id(project_id: str) -> str:
    """Validate project_id against strict safe characters to prevent path traversal."""
    cleaned = str(project_id or "").strip()
    if not _SAFE_PROJECT_ID_RE.match(cleaned):
        raise ValueError(f"無效的項目 ID：{project_id!r}")
    return cleaned


def project_dir(project_id: str) -> Path:
    safe_id = validate_project_id(project_id)
    base = PROJECTS_DIR.resolve()
    target = (base / safe_id).resolve()
    if target.parent != base:
        raise ValueError(f"項目路徑超出安全範圍：{project_id!r}")
    return target


def project_meta_file(project_id: str) -> Path:
    return project_dir(project_id) / "project.json"


def save_project(project: Project) -> Project:
    with _LOCK:
        project.updated_at = utc_now_iso()
        _atomic_write_json(project_meta_file(project.id), project.model_dump(mode="json"))
        return project


def update_project_if_exists(project_id: str, mutator) -> Optional[Project]:
    """Atomically reload, mutate, and save an existing project without resurrecting deleted projects."""
    with _LOCK:
        try:
            meta = project_meta_file(project_id)
        except ValueError:
            return None
        if not meta.exists():
            return None
        proj = load_project(project_id)
        if proj is None:
            return None
        mutator(proj)
        if not meta.exists():
            return None
        return save_project(proj)


def _relocate_project_paths(proj: Project) -> Project:
    """Resolve media/audio paths relative to current project_dir if workspace folder was moved."""
    pdir = project_dir(proj.id)
    changed = False
    if proj.media_path and not Path(proj.media_path).exists():
        candidate = pdir / Path(proj.media_path).name
        if candidate.exists():
            proj.media_path = str(candidate)
            changed = True
    if proj.audio_path and not Path(proj.audio_path).exists():
        candidate = pdir / Path(proj.audio_path).name
        if candidate.exists():
            proj.audio_path = str(candidate)
            changed = True
    if changed:
        _atomic_write_json(project_meta_file(proj.id), proj.model_dump(mode="json"))
    return proj


def load_project(project_id: str) -> Optional[Project]:
    with _LOCK:
        try:
            meta = project_meta_file(project_id)
        except ValueError:
            return None
        if not meta.exists():
            return None
        try:
            raw = json.loads(meta.read_text(encoding="utf-8"))
            return _relocate_project_paths(Project.model_validate(raw))
        except Exception:
            return None


def list_projects() -> list[Project]:
    with _LOCK:
        items: list[Project] = []
        if not PROJECTS_DIR.exists():
            return items
        for entry in PROJECTS_DIR.iterdir():
            if entry.is_dir():
                meta = entry / "project.json"
                if meta.exists():
                    try:
                        raw = json.loads(meta.read_text(encoding="utf-8"))
                        items.append(_relocate_project_paths(Project.model_validate(raw)))
                    except Exception:
                        continue
        items.sort(key=lambda p: p.created_at, reverse=True)
        return items


def list_project_summaries() -> list[dict]:
    """Lightweight sidebar project listing that avoids Pydantic-validating every cue/word array."""
    with _LOCK:
        items: list[dict] = []
        if not PROJECTS_DIR.exists():
            return items
        for entry in PROJECTS_DIR.iterdir():
            if not entry.is_dir():
                continue
            meta = entry / "project.json"
            if not meta.exists():
                continue
            try:
                raw = json.loads(meta.read_text(encoding="utf-8"))
                cues = raw.get("cues") or []
                items.append({
                    "id": raw.get("id") or entry.name,
                    "name": raw.get("name") or entry.name,
                    "original_filename": raw.get("original_filename") or "",
                    "status": raw.get("status") or "completed",
                    "progress": raw.get("progress", 0.0),
                    "stage_message": raw.get("stage_message") or "",
                    "error": raw.get("error"),
                    "asr_model": raw.get("asr_model") or "",
                    "source_language": raw.get("source_language") or "yue",
                    "target_style": raw.get("target_style") or "both",
                    "active_style": raw.get("active_style") or "spoken",
                    "cue_count": len(cues),
                    "media_info": raw.get("media_info") or {},
                    "hardsub_outputs": raw.get("hardsub_outputs") or [],
                    "created_at": raw.get("created_at") or "",
                    "updated_at": raw.get("updated_at") or "",
                })
            except Exception:
                continue
        items.sort(key=lambda p: p.get("created_at") or "", reverse=True)
        return items


def delete_project(project_id: str) -> bool:
    with _LOCK:
        try:
            pdir = project_dir(project_id)
        except ValueError:
            return False
        if not pdir.exists():
            return False
        shutil.rmtree(pdir, ignore_errors=True)
        return True


# --- Automatic On-Disk Cue Snapshots (Backup & Restore) ---

MAX_PROJECT_BACKUPS = 15


def _project_backups_dir(project_id: str) -> Path:
    return project_dir(project_id) / "backups"


def _sample_cue_text(cues: list[SubtitleCue]) -> str:
    for c in cues:
        txt = (c.english_text or c.spoken_text or c.written_text or c.translated_text or "").strip()
        if txt:
            return txt[:48]
    return ""


def create_cues_backup(project: Project, reason: str = "自動備份") -> Optional[dict]:
    """Persist an atomic snapshot of a project's cues before any bulk/destructive mutation."""
    if not project or not project.cues:
        return None
    with _LOCK:
        bdir = _project_backups_dir(project.id)
        bdir.mkdir(parents=True, exist_ok=True)
        now = utc_now_iso()
        stamp = now.replace(":", "").replace("-", "").replace("+00:00", "Z").replace(".", "")[:16]
        backup_id = f"bak_{stamp}_{uuid.uuid4().hex[:6]}"
        payload = {
            "id": backup_id,
            "reason": reason,
            "created_at": now,
            "source_language": project.source_language,
            "active_style": project.active_style.value,
            "translated_language": project.translated_language,
            "cue_count": len(project.cues),
            "sample": _sample_cue_text(project.cues),
            "cues": [c.model_dump(mode="json") for c in project.cues],
        }
        _atomic_write_json(bdir / f"{backup_id}.json", payload)

        # Prune oldest snapshots beyond MAX_PROJECT_BACKUPS
        files = sorted(bdir.glob("bak_*.json"), key=lambda p: p.name, reverse=True)
        for stale in files[MAX_PROJECT_BACKUPS:]:
            stale.unlink(missing_ok=True)

        return {k: v for k, v in payload.items() if k != "cues"}


def list_cues_backups(project_id: str) -> list[dict]:
    """List available automatic cue backups for a project, newest first."""
    with _LOCK:
        bdir = _project_backups_dir(project_id)
        if not bdir.exists():
            return []
        items: list[dict] = []
        for f in sorted(bdir.glob("bak_*.json"), key=lambda p: p.name, reverse=True):
            try:
                raw = json.loads(f.read_text(encoding="utf-8"))
                items.append({
                    "id": raw.get("id") or f.stem,
                    "reason": raw.get("reason") or "自動備份",
                    "created_at": raw.get("created_at") or "",
                    "source_language": raw.get("source_language") or "yue",
                    "active_style": raw.get("active_style") or "spoken",
                    "translated_language": raw.get("translated_language") or "",
                    "cue_count": int(raw.get("cue_count") or len(raw.get("cues") or [])),
                    "sample": raw.get("sample") or "",
                })
            except Exception:
                continue
        return items


def restore_cues_backup(project_id: str, backup_id: str) -> Optional[Project]:
    """Restore cues from a saved backup snapshot, safely backing up current cues first."""
    safe_id = Path(backup_id).name
    with _LOCK:
        proj = load_project(project_id)
        if not proj:
            return None
        bfile = _project_backups_dir(project_id) / f"{safe_id}.json"
        if not bfile.is_file():
            return None
        try:
            raw = json.loads(bfile.read_text(encoding="utf-8"))
            restored_cues = [SubtitleCue.model_validate(c) for c in (raw.get("cues") or [])]
        except Exception:
            return None

        # Back up current state before replacing so restore itself is always reversible
        if proj.cues:
            create_cues_backup(proj, reason="還原備份前")

        proj.cues = restored_cues
        if raw.get("source_language") in ("yue", "en"):
            proj.source_language = raw["source_language"]
        if raw.get("translated_language") is not None:
            proj.translated_language = str(raw.get("translated_language") or "")
        raw_style = raw.get("active_style")
        if raw_style:
            try:
                proj.active_style = StyleMode(raw_style)
            except ValueError:
                pass
        save_project(proj)
        return proj


# --- Subtitle Style Presets ---

def default_style_presets() -> list[StylePreset]:
    cjk_font = get_default_cjk_font_path()
    en_font = get_default_english_font_path() or cjk_font
    return [
        StylePreset(
            id="builtin_hk_reels",
            name="廣東話 Reels 風",
            builtin=True,
            options=BurnInOptions(
                style=StyleMode.SPOKEN,
                font_path=cjk_font,
                font_size=56,
                text_color="#FFFFFF",
                secondary_color="#FDE047",
                stroke_color="#000000",
                stroke_width=3,
                bg_enabled=True,
                bg_color="#000000",
                bg_opacity=0.58,
                pos_x=0.5,
                pos_y=0.84,
                max_width_ratio=0.88,
                output_resolution="source",
                output_fps="source",
            ),
        ),
        StylePreset(
            id="builtin_en_editorial",
            name="英文財經風",
            builtin=True,
            options=BurnInOptions(
                style=StyleMode.ENGLISH,
                font_path=en_font,
                font_size=48,
                text_color="#FFFFFF",
                secondary_color="#FDE047",
                stroke_color="#000000",
                stroke_width=2,
                bg_enabled=True,
                bg_color="#000000",
                bg_opacity=0.72,
                pos_x=0.5,
                pos_y=0.82,
                max_width_ratio=0.86,
                output_resolution="source",
                output_fps="source",
            ),
        ),
        StylePreset(
            id="builtin_bilingual_yt",
            name="粵英雙語 YouTube",
            builtin=True,
            options=BurnInOptions(
                style=StyleMode.SPOKEN_EN,
                font_path=cjk_font,
                font_size=52,
                text_color="#FFFFFF",
                secondary_color="#FDE047",
                stroke_color="#000000",
                stroke_width=3,
                bg_enabled=True,
                bg_color="#000000",
                bg_opacity=0.62,
                pos_x=0.5,
                pos_y=0.88,
                max_width_ratio=0.90,
                output_resolution="source",
                output_fps="source",
            ),
        ),
        StylePreset(
            id="builtin_clean_minimal",
            name="無底框極簡白字",
            builtin=True,
            options=BurnInOptions(
                style=StyleMode.SPOKEN,
                font_path=cjk_font,
                font_size=58,
                text_color="#FFFFFF",
                secondary_color="#FDE047",
                stroke_color="#000000",
                stroke_width=5,
                bg_enabled=False,
                bg_color="#000000",
                bg_opacity=0.0,
                shadow_enabled=True,
                shadow_opacity=0.80,
                shadow_offset=4,
                shadow_blur=8,
                pos_x=0.5,
                pos_y=0.85,
                max_width_ratio=0.88,
                output_resolution="source",
                output_fps="source",
            ),
        ),
        StylePreset(
            id="builtin_viral_karaoke",
            name="爆款卡拉OK短片",
            builtin=True,
            options=BurnInOptions(
                style=StyleMode.SPOKEN,
                font_path=cjk_font,
                font_size=60,
                text_color="#FFFFFF",
                secondary_color="#FDE047",
                stroke_color="#000000",
                stroke_width=4,
                bg_enabled=False,
                bg_color="#000000",
                bg_opacity=0.0,
                shadow_enabled=True,
                shadow_opacity=0.85,
                shadow_offset=5,
                shadow_blur=8,
                emphasis_enabled=True,
                emphasis_color="#FACC15",
                karaoke_mode="pill",
                karaoke_color="#FDE047",
                karaoke_text_color="#111827",
                pos_x=0.5,
                pos_y=0.78,
                max_width_ratio=0.86,
                output_resolution="source",
                output_fps="source",
            ),
        ),
    ]


def load_style_presets() -> list[StylePreset]:
    with _LOCK:
        if not PRESETS_FILE.exists():
            presets = default_style_presets()
            save_style_presets(presets)
            return presets
        try:
            raw = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
            items = raw.get("presets", []) if isinstance(raw, dict) else raw
            presets = [StylePreset.model_validate(item) for item in items]
            if not presets:
                presets = default_style_presets()
                save_style_presets(presets)
                return presets
            # Append any newly added built-in presets without overwriting existing ones
            existing_ids = {p.id for p in presets}
            added = False
            for bp in default_style_presets():
                if bp.id not in existing_ids:
                    presets.append(bp)
                    added = True
            if added:
                save_style_presets(presets)
            return presets
        except Exception:
            presets = default_style_presets()
            save_style_presets(presets)
            return presets


def save_style_presets(presets: list[StylePreset]) -> list[StylePreset]:
    with _LOCK:
        payload = {"presets": [p.model_dump(mode="json") for p in presets]}
        _atomic_write_json(PRESETS_FILE, payload)
        return presets


def upsert_style_preset(
    name: str,
    options: BurnInOptions,
    *,
    preset_id: Optional[str] = None,
) -> tuple[StylePreset, list[StylePreset]]:
    with _LOCK:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("預設名稱不可為空")
        presets = load_style_presets()
        now = utc_now_iso()

        target: Optional[StylePreset] = None
        if preset_id:
            target = next((p for p in presets if p.id == preset_id), None)
        if target is None:
            target = next((p for p in presets if p.name.strip().lower() == clean_name.lower()), None)

        if target is not None:
            target.name = clean_name
            target.options = options
            target.updated_at = now
        else:
            target = StylePreset(
                id=f"preset_{uuid.uuid4().hex[:10]}",
                name=clean_name,
                builtin=False,
                options=options,
                created_at=now,
                updated_at=now,
            )
            # Insert user custom presets right at the front for instant access
            presets.insert(0, target)

        save_style_presets(presets)
        return target, presets


def delete_style_preset(preset_id: str) -> tuple[Optional[str], list[StylePreset]]:
    """Delete a custom style preset. Returns `(error_reason, updated_presets)`."""
    with _LOCK:
        presets = load_style_presets()
        target = next((p for p in presets if p.id == preset_id), None)
        if target is None:
            return "not_found", presets
        if target.builtin:
            return "builtin", presets
        presets = [p for p in presets if p.id != preset_id]
        save_style_presets(presets)
        return None, presets
