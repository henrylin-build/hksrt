"""FFprobe/FFmpeg media inspection, WAV audio extraction, waveform peaks, and resolution/FPS helpers."""

from __future__ import annotations

import array
import json
import subprocess
import wave
from pathlib import Path
from typing import Optional

from .config import RESOLUTION_PRESETS, resolve_ffmpeg_binaries
from .models import MediaInfo

# Compat alias for Tauri / PR #7 callers
find_ffmpeg_bins = resolve_ffmpeg_binaries


def _ensure_ffmpeg() -> tuple[str, str]:
    ffmpeg, ffprobe = resolve_ffmpeg_binaries()
    if not ffmpeg or not ffprobe:
        raise RuntimeError("找不到 ffmpeg / ffprobe，請先安裝：brew install ffmpeg")
    return ffmpeg, ffprobe


def probe_media(media_path: Path) -> MediaInfo:
    """Inspect media file duration, resolution, fps, and stream availability."""
    _, ffprobe = _ensure_ffmpeg()
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout or "{}")

    duration = float(data.get("format", {}).get("duration") or 0.0)
    file_size = int(data.get("format", {}).get("size") or media_path.stat().st_size)

    width = 0
    height = 0
    fps = 30.0
    has_video = False
    has_audio = False

    for stream in data.get("streams", []):
        codec_type = stream.get("codec_type")
        if codec_type == "video" and not has_video:
            # Skip attached album art images in audio files
            disposition = stream.get("disposition", {})
            if disposition.get("attached_pic"):
                continue
            has_video = True
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            # Honor smartphone/iPhone rotation metadata so 9:16 portrait MOV/MP4 clips report upright W×H
            rotation = 0
            raw_rot = (stream.get("tags") or {}).get("rotate")
            if raw_rot is not None:
                try:
                    rotation = int(round(float(raw_rot)))
                except Exception:
                    rotation = 0
            if rotation == 0:
                for sd in stream.get("side_data_list") or []:
                    if "rotation" in sd:
                        try:
                            rotation = int(round(float(sd["rotation"])))
                            break
                        except Exception:
                            pass
            if abs(rotation) % 180 == 90 and width > 0 and height > 0:
                width, height = height, width

            fps = 30.0
            for rate_str in (stream.get("avg_frame_rate"), stream.get("r_frame_rate")):
                if not rate_str or "/" not in str(rate_str):
                    continue
                try:
                    num, den = str(rate_str).split("/", 1)
                    num_f, den_f = float(num), float(den)
                    if num_f > 0 and den_f > 0:
                        fps = round(num_f / den_f, 3)
                        break
                except Exception:
                    continue
        elif codec_type == "audio":
            has_audio = True

    return MediaInfo(
        duration=round(duration, 3),
        width=width,
        height=height,
        fps=fps,
        has_video=has_video,
        has_audio=has_audio,
        file_size=file_size,
    )


def extract_audio_wav(media_path: Path, wav_path: Path) -> Path:
    """Extract 16kHz mono 16-bit PCM WAV optimal for Whisper ASR."""
    ffmpeg, _ = _ensure_ffmpeg()
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-i", str(media_path),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        str(wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"音軌抽取失敗：{proc.stderr[-400:]}")
    return wav_path


def extract_slowed_audio_wav(input_path: Path, out_wav_path: Path, tempo: float = 0.85) -> Path:
    """Time-stretch audio (pitch-preserved via FFmpeg `atempo`) to 16kHz mono WAV for fast/sped-up speech ASR."""
    if not (0.5 <= tempo <= 1.0):
        raise ValueError(f"tempo 必須介乎 0.5 至 1.0，收到：{tempo}")
    ffmpeg, _ = _ensure_ffmpeg()
    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-i", str(input_path),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-af", f"atempo={tempo:.4f}",
        "-c:a", "pcm_s16le",
        str(out_wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        out_wav_path.unlink(missing_ok=True)
        raise RuntimeError(f"慢速音軌產生失敗：{proc.stderr[-400:]}")
    return out_wav_path


def extract_preview_audio_wav(media_path: Path, wav_path: Path) -> Path:
    """Extract 48kHz stereo 16-bit PCM WAV for clean, artifact-free browser audio playback.

    - 48kHz stereo matches macOS CoreAudio's native output rate (avoids browser resampling buzz).
    - Triangular dither + -1.5dB headroom prevents inter-sample 0dBFS clipping static on loud speech peaks.
    - Works in every browser (Safari, Chrome, Firefox, Chromium webviews) regardless of source container/codec.
    """
    ffmpeg, _ = _ensure_ffmpeg()
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    import uuid

    tmp_path = wav_path.with_name(f".{wav_path.stem}.{uuid.uuid4().hex[:8]}.tmp.wav")
    cmd = [
        ffmpeg,
        "-y",
        "-i", str(media_path),
        "-vn",
        "-ac", "2",
        "-af", "aresample=48000:dither_method=triangular,volume=-1.5dB",
        "-c:a", "pcm_s16le",
        str(tmp_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"預覽音軌抽取失敗：{proc.stderr[-400:]}")
    tmp_path.replace(wav_path)
    return wav_path


def compute_waveform(wav_path: Path, num_bins: int = 240) -> list[float]:
    """Compute normalized amplitude peaks (0..1) for timeline scrubber visualization."""
    if not wav_path.exists():
        return []
    try:
        with wave.open(str(wav_path), "rb") as wf:
            n_frames = wf.getnframes()
            if n_frames == 0:
                return []
            raw = wf.readframes(n_frames)
        samples = array.array("h")
        samples.frombytes(raw)
        total = len(samples)
        if total == 0:
            return []
        step = max(1, total // num_bins)
        peaks: list[float] = []
        max_peak = 1
        for i in range(0, total, step):
            chunk = samples[i : i + step]
            if not chunk:
                continue
            p = max(abs(min(chunk)), abs(max(chunk)))
            peaks.append(p)
            if p > max_peak:
                max_peak = p
        return [round(p / max_peak, 3) for p in peaks[:num_bins]]
    except Exception:
        return []


RESOLUTION_SHORT_SIDE: dict[str, int] = {
    str(p["id"]): int(p["short_side"])
    for p in RESOLUTION_PRESETS
    if p.get("short_side") is not None
}


def compute_target_resolution(src_w: int, src_h: int, preset: str = "source") -> tuple[int, int]:
    """Compute even (width, height) for the requested resolution preset while preserving aspect ratio.

    Presets are defined by the video's short side so both horizontal (e.g. 16:9 -> 3840x2160)
    and vertical (e.g. 9:16 -> 2160x3840) videos scale cleanly without distortion.
    """
    w = max(2, int(src_w))
    h = max(2, int(src_h))
    if preset == "source" or preset not in RESOLUTION_SHORT_SIDE:
        return (w - (w % 2), h - (h % 2))

    target_short = RESOLUTION_SHORT_SIDE[preset]
    short_side = min(w, h)
    ratio = target_short / float(short_side)
    out_w = max(2, int(round(w * ratio / 2.0)) * 2)
    out_h = max(2, int(round(h * ratio / 2.0)) * 2)
    return (out_w, out_h)


def resolve_target_fps(src_fps: float, preset: str = "source") -> Optional[int]:
    """Resolve explicit FFmpeg target CFR frame rate, or None to preserve source FPS.

    Default 'source' preserves original frame rate. Explicit '60'/'30'/'24' enforce CFR.
    Legacy 'auto' caps >60.5fps sources to 60fps CFR.
    """
    if preset == "source" or not preset:
        return None
    if preset in ("24", "30", "60"):
        return int(preset)
    if preset == "auto" and src_fps and src_fps > 60.5:
        return 60
    return None


def format_effective_fps_label(src_fps: float, preset: str = "source") -> str:
    """Return human-readable effective output FPS label such as '60fps' or '29.97fps'."""
    target = resolve_target_fps(src_fps, preset)
    val = float(target) if target is not None else float(src_fps or 30.0)
    if abs(val - round(val)) < 0.01:
        return f"{int(round(val))}fps"
    return f"{val:.2f}".rstrip("0").rstrip(".") + "fps"

