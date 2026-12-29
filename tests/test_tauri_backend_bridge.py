"""Tests for Tauri v2 backend alignment: FFmpeg isolation, unified paths, health, and glossary export."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.config as cfg
import backend.media as media


def _make_exec(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_api_glossary_export_headers_and_payload(client: TestClient):
    """GET /api/glossary/export returns downloadable UTF-8 JSON matching GET /api/glossary."""
    custom_payload = {
        "use_builtin_hk_fixes": True,
        "prompt_hints": ["香港創作者", "Tauri 桌面版", "廣東話字幕"],
        "rules": [
            {
                "id": "r_hk_1",
                "source": "的士司機",
                "target": "的士大佬",
                "category": "香港用語",
                "case_sensitive": False,
                "enabled": True,
            },
        ],
    }
    put_res = client.put("/api/glossary", json=custom_payload)
    assert put_res.status_code == 200

    api_glossary = client.get("/api/glossary").json()
    export_res = client.get("/api/glossary/export")
    assert export_res.status_code == 200
    assert export_res.headers["content-type"] == "application/json; charset=utf-8"
    assert export_res.headers["content-disposition"] == 'attachment; filename="hksrt_glossary.json"'
    assert export_res.headers.get("cache-control") == "no-store"

    # UTF-8 Chinese characters must remain unescaped for human-readable exports
    raw_text = export_res.content.decode("utf-8")
    assert "香港創作者" in raw_text
    assert "的士大佬" in raw_text
    assert json.loads(raw_text) == api_glossary


def test_resolve_ffmpeg_binaries_frozen_strict_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """In frozen mode, NEVER fall back to PATH or /opt/homebrew/bin; allow bundled or explicit env override."""
    fake_bundle = tmp_path / "bundle"
    fake_exe = tmp_path / "app" / "HKSRT"
    fake_exe.parent.mkdir(parents=True, exist_ok=True)
    fake_exe.write_text("", encoding="utf-8")

    fake_homebrew = tmp_path / "opt_homebrew" / "bin"
    _make_exec(fake_homebrew / "ffmpeg")
    _make_exec(fake_homebrew / "ffprobe")

    monkeypatch.setattr(cfg, "IS_FROZEN", True)
    monkeypatch.setattr(cfg, "BUNDLE_DIR", fake_bundle)
    monkeypatch.setattr(cfg, "DEV_FFMPEG_FALLBACK_DIRS", (fake_homebrew,))
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.delenv("HKSRT_FFMPEG_BIN", raising=False)
    monkeypatch.delenv("HKSRT_FFPROBE_BIN", raising=False)
    monkeypatch.setattr(
        cfg.shutil,
        "which",
        lambda name: str(fake_homebrew / name),
    )

    # 1. Missing bundled binaries -> MUST NOT leak PATH or Homebrew binaries
    assert cfg.resolve_ffmpeg_binaries() == (None, None)

    # 2. Bundled binaries inside _internal/bin (PyInstaller --onedir Tauri sidecar layout)
    internal_ffmpeg = _make_exec(fake_exe.parent / "_internal" / "bin" / "ffmpeg")
    internal_ffprobe = _make_exec(fake_exe.parent / "_internal" / "bin" / "ffprobe")
    assert cfg.resolve_ffmpeg_binaries() == (str(internal_ffmpeg), str(internal_ffprobe))

    # 3. Bundled binaries inside BUNDLE_DIR/bin take priority over _internal/bin
    bundled_ffmpeg = _make_exec(fake_bundle / "bin" / "ffmpeg")
    bundled_ffprobe = _make_exec(fake_bundle / "bin" / "ffprobe")
    assert cfg.resolve_ffmpeg_binaries() == (str(bundled_ffmpeg), str(bundled_ffprobe))

    # 4. Explicit HKSRT_FFMPEG_BIN / HKSRT_FFPROBE_BIN env override works when set
    override_ffmpeg = _make_exec(tmp_path / "override" / "ffmpeg")
    override_ffprobe = _make_exec(tmp_path / "override" / "ffprobe")
    monkeypatch.setenv("HKSRT_FFMPEG_BIN", str(override_ffmpeg))
    monkeypatch.setenv("HKSRT_FFPROBE_BIN", str(override_ffprobe))
    assert cfg.resolve_ffmpeg_binaries() == (str(override_ffmpeg), str(override_ffprobe))


def test_resolve_ffmpeg_binaries_dev_precedence_and_media_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """In dev mode, resolve env -> packaging/bin -> PATH -> fallback dirs, and preserve media.find_ffmpeg_bins."""
    assert media.find_ffmpeg_bins is cfg.resolve_ffmpeg_binaries

    fake_repo = tmp_path / "repo"
    hb_dir = tmp_path / "homebrew" / "bin"
    usr_local_dir = tmp_path / "usr_local" / "bin"

    env_ffmpeg = _make_exec(tmp_path / "env" / "ffmpeg")
    env_ffprobe = _make_exec(tmp_path / "env" / "ffprobe")
    pkg_ffmpeg = _make_exec(fake_repo / "packaging" / "bin" / "ffmpeg")
    pkg_ffprobe = _make_exec(fake_repo / "packaging" / "bin" / "ffprobe")
    path_ffmpeg = _make_exec(tmp_path / "path" / "ffmpeg")
    path_ffprobe = _make_exec(tmp_path / "path" / "ffprobe")
    hb_ffmpeg = _make_exec(hb_dir / "ffmpeg")
    usr_ffprobe = _make_exec(usr_local_dir / "ffprobe")

    monkeypatch.setattr(cfg, "IS_FROZEN", False)
    monkeypatch.setattr(cfg, "BASE_DIR", fake_repo)
    monkeypatch.setattr(cfg, "DEV_FFMPEG_FALLBACK_DIRS", (hb_dir, usr_local_dir))
    monkeypatch.setattr(
        cfg.shutil,
        "which",
        lambda name: str(path_ffmpeg if name == "ffmpeg" else path_ffprobe),
    )

    # 1. Explicit env override wins
    monkeypatch.setenv("HKSRT_FFMPEG_BIN", str(env_ffmpeg))
    monkeypatch.setenv("HKSRT_FFPROBE_BIN", str(env_ffprobe))
    assert media.find_ffmpeg_bins() == (str(env_ffmpeg), str(env_ffprobe))

    # Non-executable env override is ignored and falls through to packaging/bin
    non_exec = tmp_path / "non_exec_ffmpeg"
    non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("HKSRT_FFMPEG_BIN", str(non_exec))
    monkeypatch.delenv("HKSRT_FFPROBE_BIN", raising=False)
    assert cfg.resolve_ffmpeg_binaries() == (str(pkg_ffmpeg), str(pkg_ffprobe))

    # 2. Remove packaging/bin -> falls through to shutil.which (PATH)
    monkeypatch.delenv("HKSRT_FFMPEG_BIN", raising=False)
    pkg_ffmpeg.unlink()
    pkg_ffprobe.unlink()
    assert cfg.resolve_ffmpeg_binaries() == (str(path_ffmpeg), str(path_ffprobe))

    # 3. Empty PATH -> falls through to DEV_FFMPEG_FALLBACK_DIRS in priority order
    monkeypatch.setattr(cfg.shutil, "which", lambda _name: None)
    assert cfg.resolve_ffmpeg_binaries() == (str(hb_ffmpeg), str(usr_ffprobe))


def test_unified_data_and_model_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify HKSRT_DATA_DIR and HF_HOME defaults & overrides align across dev and frozen modes."""
    fake_support = tmp_path / "Library" / "Application Support" / "HKSRT"
    fake_repo = tmp_path / "repo"

    monkeypatch.setattr(cfg, "APP_SUPPORT_DIR", fake_support)
    monkeypatch.setattr(cfg, "BASE_DIR", fake_repo)
    monkeypatch.delenv("HKSRT_DATA_DIR", raising=False)
    monkeypatch.delenv("CANTOSRT_DATA_DIR", raising=False)
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)

    # Defaults
    assert cfg.resolve_data_dir(is_frozen=True) == fake_support / "data"
    assert cfg.resolve_data_dir(is_frozen=False) == fake_repo / "data"
    assert cfg.resolve_hf_home(is_frozen=True) == fake_support / "models"
    assert cfg.resolve_hf_home(is_frozen=False) is None

    # Explicit overrides respected in both modes
    custom_data = tmp_path / "custom_data"
    custom_models = tmp_path / "custom_models"
    monkeypatch.setenv("HKSRT_DATA_DIR", str(custom_data))
    monkeypatch.setenv("HF_HOME", str(custom_models))
    assert cfg.resolve_data_dir(is_frozen=True) == custom_data
    assert cfg.resolve_data_dir(is_frozen=False) == custom_data
    assert cfg.resolve_hf_home(is_frozen=True) == custom_models
    assert cfg.resolve_hf_home(is_frozen=False) == custom_models

    # HF_HUB_CACHE without HF_HOME leaves HF_HOME untouched
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub_cache"))
    assert cfg.resolve_hf_home(is_frozen=True) is None


def test_api_health_fields_and_resolve_ffmpeg_delegation(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """GET /api/health delegates to resolve_ffmpeg_binaries() and preserves all required metadata fields."""
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    for key in (
        "status",
        "frozen",
        "ffmpeg",
        "ffmpeg_path",
        "ffprobe_path",
        "fonts",
        "style_meta",
        "translation_languages",
        "resolution_presets",
    ):
        assert key in body, f"Missing /api/health field: {key}"
    assert body["status"] == "ok"
    assert body["frozen"] is False
    assert body["ffmpeg"] is True
    assert body["ffmpeg_path"]
    assert body["ffprobe_path"]

    # Reflects frozen flag & missing ffmpeg binaries cleanly
    monkeypatch.setattr(cfg, "IS_FROZEN", True)
    monkeypatch.setattr(cfg, "resolve_ffmpeg_binaries", lambda: (None, None))
    frozen_body = client.get("/api/health").json()
    assert frozen_body["frozen"] is True
    assert frozen_body["ffmpeg"] is False
    assert frozen_body["ffmpeg_path"] is None
    assert frozen_body["ffprobe_path"] is None
