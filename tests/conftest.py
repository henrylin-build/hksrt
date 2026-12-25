"""Shared pytest fixtures for HKSRT test suite."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def generate_sample_video(
    out_mp4: Path,
    *,
    duration: float = 2.0,
    size: str = "640x360",
    fps: int = 24,
) -> Path:
    """Create a real small H.264 + AAC clip via ffmpeg."""
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"color=c=#1e293b:s={size}:d={duration}:r={fps}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_mp4


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-cached 2.0s H.264 + AAC clip reused across fast API tests."""
    media_dir = tmp_path_factory.mktemp("hksrt_media")
    return generate_sample_video(media_dir / "sample_2s.mp4", duration=2.0)


@pytest.fixture
def make_video(tmp_path: Path) -> Callable[..., Path]:
    """Per-test factory for custom duration/resolution/FPS test clips."""
    def _factory(
        filename: str = "clip.mp4",
        *,
        duration: float = 2.4,
        size: str = "640x360",
        fps: int = 24,
    ) -> Path:
        return generate_sample_video(
            tmp_path / filename,
            duration=duration,
            size=size,
            fps=fps,
        )
    return _factory


@pytest.fixture
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate DATA_DIR, PROJECTS_DIR, and JSON config files to a clean tmp_path."""
    import backend.config as cfg
    import backend.storage as st

    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)

    for mod in (cfg, st):
        if hasattr(mod, "DATA_DIR"):
            monkeypatch.setattr(mod, "DATA_DIR", tmp_path)
        monkeypatch.setattr(mod, "PROJECTS_DIR", projects_dir)
        monkeypatch.setattr(mod, "GLOSSARY_FILE", tmp_path / "glossary.json")
        monkeypatch.setattr(mod, "SETTINGS_FILE", tmp_path / "settings.json")
        monkeypatch.setattr(mod, "PRESETS_FILE", tmp_path / "style_presets.json")

    return tmp_path


@pytest.fixture
def client(isolated_data_dir: Path):
    """FastAPI TestClient backed by an isolated temporary data directory."""
    from backend.main import app

    with TestClient(app) as tc:
        yield tc


@pytest.fixture
def upload_sample_project(client: TestClient, sample_video: Path) -> Callable[..., str]:
    """Helper fixture to upload the cached sample clip with auto_start=false and return project_id."""
    def _upload(filename: str = "香港測試.mp4", **extra_form: str) -> str:
        data = {"auto_start": "false", **extra_form}
        with sample_video.open("rb") as f:
            res = client.post(
                "/api/projects/upload",
                files=[("files", (filename, f, "video/mp4"))],
                data=data,
            )
        assert res.status_code == 200, res.text
        return res.json()["projects"][0]["id"]
    return _upload
