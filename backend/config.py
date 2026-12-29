"""Application configuration, paths, curated HK Cantonese models, and font discovery."""

from __future__ import annotations

import glob
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

IS_FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(__file__).resolve().parent.parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
FRONTEND_DIR = (BUNDLE_DIR / "frontend") if IS_FROZEN else (BASE_DIR / "frontend")
APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "HKSRT"

DEV_FFMPEG_FALLBACK_DIRS: tuple[Path, ...] = (
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path("/opt/local/bin"),
)


def resolve_data_dir(*, is_frozen: Optional[bool] = None) -> Path:
    """Resolve HKSRT data directory, respecting HKSRT_DATA_DIR in both dev and frozen modes."""
    frozen = IS_FROZEN if is_frozen is None else is_frozen
    env_dir = (os.environ.get("HKSRT_DATA_DIR") or os.environ.get("CANTOSRT_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return (APP_SUPPORT_DIR / "data") if frozen else (BASE_DIR / "data")


def resolve_hf_home(*, is_frozen: Optional[bool] = None) -> Optional[Path]:
    """Resolve Hugging Face cache root (defaults to Application Support/HKSRT/models when frozen)."""
    env_hf = (os.environ.get("HF_HOME") or "").strip()
    if env_hf:
        return Path(env_hf).expanduser()
    if (os.environ.get("HF_HUB_CACHE") or "").strip():
        return None
    frozen = IS_FROZEN if is_frozen is None else is_frozen
    if frozen:
        return APP_SUPPORT_DIR / "models"
    return None


# In packaged macOS .app / Tauri sidecar mode, keep downloaded AI models neatly inside Application Support
_default_hf_home = resolve_hf_home()
if IS_FROZEN and _default_hf_home is not None and not os.environ.get("HF_HOME"):
    _default_hf_home.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(_default_hf_home)

DATA_DIR = resolve_data_dir()
PROJECTS_DIR = DATA_DIR / "projects"
EXPORTS_DIR = DATA_DIR / "exports"
TEMP_DIR = DATA_DIR / "tmp"
GLOSSARY_FILE = DATA_DIR / "glossary.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
PRESETS_FILE = DATA_DIR / "style_presets.json"

for _d in (DATA_DIR, PROJECTS_DIR, EXPORTS_DIR, TEMP_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _resolve_env_binary(env_var: str) -> Optional[str]:
    raw = (os.environ.get(env_var) or "").strip()
    if not raw:
        return None
    cand = Path(raw).expanduser()
    return str(cand) if _is_executable_file(cand) else None


def resolve_ffmpeg_binaries() -> tuple[Optional[str], Optional[str]]:
    """Locate ffmpeg and ffprobe with strict Gate 1 isolation in frozen builds.

    - Frozen (`IS_FROZEN == True`): uses explicit `HKSRT_FFMPEG_BIN` / `HKSRT_FFPROBE_BIN`
      override if set, otherwise searches ONLY bundled static `bin/` directories and NEVER
      falls back to `PATH`, `/opt/homebrew/bin`, `/usr/local/bin`, or `/opt/local/bin`.
    - Development (`IS_FROZEN == False`): resolves in order:
      1. `HKSRT_FFMPEG_BIN` / `HKSRT_FFPROBE_BIN` env vars
      2. `<repo>/packaging/bin/`
      3. `shutil.which()` (`PATH`)
      4. `/opt/homebrew/bin`, `/usr/local/bin`, `/opt/local/bin`
    """
    ffmpeg_path = _resolve_env_binary("HKSRT_FFMPEG_BIN")
    ffprobe_path = _resolve_env_binary("HKSRT_FFPROBE_BIN")

    if IS_FROZEN:
        exe_parent = Path(sys.executable).resolve().parent
        frozen_dirs = (
            BUNDLE_DIR / "bin",
            exe_parent / "bin",
            exe_parent / "_internal" / "bin",
            exe_parent.parent / "Resources" / "bin",
            exe_parent.parent / "Frameworks" / "bin",
        )
        for d in frozen_dirs:
            if not ffmpeg_path:
                cand = d / "ffmpeg"
                if _is_executable_file(cand):
                    ffmpeg_path = str(cand)
            if not ffprobe_path:
                cand = d / "ffprobe"
                if _is_executable_file(cand):
                    ffprobe_path = str(cand)
        return ffmpeg_path, ffprobe_path

    packaging_bin = BASE_DIR / "packaging" / "bin"
    if not ffmpeg_path:
        cand = packaging_bin / "ffmpeg"
        if _is_executable_file(cand):
            ffmpeg_path = str(cand)
    if not ffprobe_path:
        cand = packaging_bin / "ffprobe"
        if _is_executable_file(cand):
            ffprobe_path = str(cand)

    if not ffmpeg_path:
        ffmpeg_path = shutil.which("ffmpeg")
    if not ffprobe_path:
        ffprobe_path = shutil.which("ffprobe")

    if not ffmpeg_path or not ffprobe_path:
        for d in DEV_FFMPEG_FALLBACK_DIRS:
            if not ffmpeg_path:
                cand = d / "ffmpeg"
                if _is_executable_file(cand):
                    ffmpeg_path = str(cand)
            if not ffprobe_path:
                cand = d / "ffprobe"
                if _is_executable_file(cand):
                    ffprobe_path = str(cand)

    return ffmpeg_path, ffprobe_path

ALLOWED_MEDIA_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts",
    ".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus",
}

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts"}

ASR_MODELS: list[dict[str, Any]] = [
    {
        "id": "mlx-community/Qwen3-ASR-1.7B-8bit",
        "name": "Qwen3-ASR 1.7B + ForcedAligner (8-bit MLX)",
        "badge": "新推薦 / 粵英雙強",
        "size_hint": "~2.3 GB + 0.7 GB",
        "backend": "qwen3_asr",
        "language": "Cantonese",
        "languages": ["yue", "en"],
        "description": "原生支援香港廣東話、中英夾雜同英文，語意準確度大幅減少同音錯字，自動配搭 Qwen3-ForcedAligner-0.6B 詞級時間對齊。",
    },
    {
        "id": "mlx-community/Qwen3-ASR-0.6B-8bit",
        "name": "Qwen3-ASR 0.6B + ForcedAligner (8-bit MLX)",
        "badge": "輕量極速 / 粵英雙強",
        "size_hint": "~0.9 GB + 0.7 GB",
        "backend": "qwen3_asr",
        "language": "Cantonese",
        "languages": ["yue", "en"],
        "description": "輕量高速版 Qwen3-ASR（8-bit MLX），同樣配搭 ForcedAligner-0.6B 詞級對齊，適合快速處理較長影片。",
    },
    {
        "id": "WinsonLi/whisper-large-v3-cantonese-mlx-4bit",
        "name": "Whisper Large-v3 廣東話微調版 (4-bit MLX)",
        "badge": "粵語 Whisper",
        "size_hint": "~950 MB",
        "backend": "whisper",
        "language": "yue",
        "languages": ["yue"],
        "description": "專為香港廣東話 (yue) 微調嘅 Whisper Large-v3 MLX 4-bit 版本，Apple Silicon 運行快、口語識別準確度高。",
    },
    {
        "id": "doggy8088/whisper-large-v2-cantonese-mlx-4bit",
        "name": "Whisper Large-v2 廣東話微調版 (4-bit MLX)",
        "badge": "粵語穩陣",
        "size_hint": "~900 MB",
        "backend": "whisper",
        "language": "zh",
        "languages": ["yue"],
        "description": "廣東話微調版 Whisper Large-v2 (4-bit MLX)，表現穩定，適合一般日常廣東話對話。",
    },
    {
        "id": "mlx-community/whisper-large-v3-turbo",
        "name": "Whisper Large-v3 Turbo (MLX)",
        "badge": "極速 / 粵英雙語",
        "size_hint": "~1.6 GB",
        "backend": "whisper",
        "language": "yue",
        "languages": ["yue", "en"],
        "description": "OpenAI 官方 Large-v3 Turbo MLX 版，處理純英文影片、大量中英夾雜同英文專有名詞表現特別出色。",
    },
    {
        "id": "mlx-community/whisper-large-v3-mlx",
        "name": "Whisper Large-v3 完整版 (MLX FP16)",
        "badge": "高精度 / 粵英通用",
        "size_hint": "~3.1 GB",
        "backend": "whisper",
        "language": "yue",
        "languages": ["yue", "en"],
        "description": "全精度 Whisper Large-v3，英文同香港廣東話精度俱佳，適合 16GB 以上 Mac 追求最高準確度。",
    },
]

ALIGNER_MODELS: list[dict[str, Any]] = [
    {
        "id": "mlx-community/Qwen3-ForcedAligner-0.6B-8bit",
        "name": "Qwen3-ForcedAligner 0.6B (8-bit MLX)",
        "badge": "詞級時間對齊",
        "size_hint": "~700 MB",
        "description": "與 Qwen3-ASR 配對使用嘅非自回歸詞級時間對齊模型，為廣東話及英文字幕提供精準字詞時間軸。",
    },
]

DEFAULT_FORCED_ALIGNER_MODEL = ALIGNER_MODELS[0]["id"]

LLM_MODELS: list[dict[str, Any]] = [
    {
        "id": "mlx-community/Qwen3-4B-Instruct-2507-4bit",
        "name": "Qwen3 4B Instruct (4-bit MLX)",
        "badge": "推薦",
        "size_hint": "~2.5 GB",
        "description": "輕量高速嘅本地 AI 模型，香港廣東話口語 ⇄ 港式書面語互譯自然流暢。",
    },
    {
        "id": "mlx-community/Qwen2.5-7B-Instruct-4bit",
        "name": "Qwen2.5 7B Instruct (4-bit MLX)",
        "badge": "高質",
        "size_hint": "~4.3 GB",
        "description": "7B 參數經典中文強項模型，語意理解更深，適合複雜長句同專業題材。",
    },
    {
        "id": "mlx-community/Qwen3-8B-4bit",
        "name": "Qwen3 8B (4-bit MLX)",
        "badge": "旗艦",
        "size_hint": "~4.9 GB",
        "description": "8B 參數旗艦本地模型，24GB RAM Mac 輕鬆暢順運行，港式用語還原度極高。",
    },
]

DEFAULT_ASR_MODEL = "mlx-community/Qwen3-ASR-1.7B-8bit"
DEFAULT_LLM_MODEL = LLM_MODELS[0]["id"]

# Canonical subtitle style metadata shared by backend filenames and frontend UI
STYLE_META: dict[str, dict[str, str]] = {
    "spoken": {
        "name": "廣東話口語（粵文）",
        "short": "口語",
        "export_suffix": "粵語口語",
        "burn_tag": "口語",
    },
    "written": {
        "name": "港式書面語（香港繁體）",
        "short": "書面語",
        "export_suffix": "港式書面語",
        "burn_tag": "書面語",
    },
    "english": {
        "name": "英文字幕 (English)",
        "short": "英文",
        "export_suffix": "英文字幕",
        "burn_tag": "英文",
    },
    "bilingual": {
        "name": "雙語對照（口語 + 書面語）",
        "short": "口語+書面",
        "export_suffix": "口語書面雙語",
        "burn_tag": "口語書面",
    },
    "spoken_en": {
        "name": "粵英雙語（口語 + 英文）",
        "short": "口語+英",
        "export_suffix": "粵英雙語",
        "burn_tag": "粵英雙語",
    },
    "written_en": {
        "name": "中英雙語（書面語 + 英文）",
        "short": "書面+英",
        "export_suffix": "中英雙語",
        "burn_tag": "中英雙語",
    },
    "translated": {
        "name": "指定語言譯文",
        "short": "譯文",
        "export_suffix": "{lang}字幕",
        "burn_tag": "{lang}",
    },
    "source_translated": {
        "name": "雙語對譯（原文 + 譯文）",
        "short": "雙語對譯",
        "export_suffix": "雙語對譯_{lang}",
        "burn_tag": "對譯_{lang}",
    },
}


def get_style_filename_tag(
    style_value: str,
    translated_label: str = "譯文",
    *,
    kind: str = "export",
) -> str:
    """Resolve safe filename suffix/tag for subtitle export or hardsub burn-in."""
    meta = STYLE_META.get(style_value, STYLE_META["spoken"])
    key = "export_suffix" if kind == "export" else "burn_tag"
    return meta[key].format(lang=translated_label or "譯文")


# Canonical output resolution presets shared by FFmpeg burn-in and frontend selector
RESOLUTION_PRESETS: list[dict[str, Any]] = [
    {"id": "source", "label": "保持原片解像度", "short": "原畫質", "short_side": None},
    {"id": "4k", "label": "4K", "short": "4K", "short_side": 2160},
    {"id": "1440p", "label": "2K (1440p)", "short": "2K", "short_side": 1440},
    {"id": "1080p", "label": "1080p Full HD", "short": "1080p", "short_side": 1080},
    {"id": "720p", "label": "720p HD", "short": "720p", "short_side": 720},
    {"id": "480p", "label": "480p SD", "short": "480p", "short_side": 480},
]


def get_allowed_model_ids() -> set[str]:
    """Return the set of curated Hugging Face model repo IDs allowed for download."""
    return {
        m["id"]
        for group in (ASR_MODELS, ALIGNER_MODELS, LLM_MODELS)
        for m in group
    }


def get_asr_backend(model_id: str) -> str:
    """Return 'qwen3_asr' or 'whisper' for the given ASR model ID."""
    for m in ASR_MODELS:
        if m["id"] == model_id:
            return m.get("backend", "whisper")
    if "qwen3-asr" in model_id.lower() or "qwen3_asr" in model_id.lower():
        return "qwen3_asr"
    return "whisper"


def get_asr_model_language(model_id: str, source_language: str = "yue") -> str:
    """Return the Whisper language code for a model ID and source audio language."""
    if source_language == "en":
        return "en"
    for m in ASR_MODELS:
        if m["id"] == model_id:
            return m["language"]
    if "large-v2" in model_id.lower() or "medium" in model_id.lower() or "small" in model_id.lower():
        return "zh"
    return "yue"


def is_cantonese_only_model(model_id: str) -> bool:
    """Return True if the model is a Cantonese-only fine-tune unsuitable for pure English audio."""
    return "cantonese" in model_id.lower()


@lru_cache(maxsize=1)
def _discover_hk_fonts_cached() -> tuple[dict[str, Any], ...]:
    """Locate macOS fonts for HK Traditional Chinese and Western business/editorial English subtitles.

    Font paths may include '#<ttc_index>' for TTC face selection or '@<variation>'
    for variable fonts (e.g. '/System/Library/Fonts/SFNS.ttf@Semibold').
    """
    candidates: list[tuple[str, str, int, str, bool]] = []

    # 1. Hong Kong Traditional Chinese fonts (support both CJK and English)
    pingfang_paths = [
        "/System/Library/Fonts/PingFang.ttc",
        *sorted(glob.glob("/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc")),
    ]
    for p in pingfang_paths:
        if os.path.isfile(p):
            candidates.append(("PingFang HK (蘋方-港)", p, 0, "cjk", True))
            break

    static_cjk_fonts = [
        ("華文黑體 (STHeiti Medium)", "/System/Library/Fonts/STHeiti Medium.ttc", 0),
        ("冬青黑體 (Hiragino Sans GB)", "/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
        ("宋體 (Songti TC)", "/System/Library/Fonts/Supplemental/Songti.ttc", 0),
        ("華文黑體細 (STHeiti Light)", "/System/Library/Fonts/STHeiti Light.ttc", 0),
    ]
    for label, path, idx in static_cjk_fonts:
        if os.path.isfile(path):
            candidates.append((label, path, idx, "cjk", True))

    # User-installed Noto Sans HK / CJK fonts
    for pattern in (
        "/Library/Fonts/*Noto*HK*.otf",
        "/Library/Fonts/*Noto*HK*.ttf",
        "/Library/Fonts/*Noto*TC*.otf",
        "/Library/Fonts/*Noto*TC*.ttf",
        str(Path.home() / "Library/Fonts/*Noto*HK*.otf"),
        str(Path.home() / "Library/Fonts/*Noto*HK*.ttf"),
        str(Path.home() / "Library/Fonts/*Noto*TC*.otf"),
        str(Path.home() / "Library/Fonts/*Noto*TC*.ttf"),
    ):
        for p in sorted(glob.glob(pattern)):
            name = Path(p).stem
            candidates.append((f"{name} (自訂字體)", p, 0, "cjk", True))

    # 2. Western business / editorial English fonts (pure English mode defaults here)
    # Prefer user-installed Inter Bold / SemiBold if present
    for pattern in (
        "/Library/Fonts/*Inter*Bold*.otf",
        "/Library/Fonts/*Inter*Bold*.ttf",
        "/Library/Fonts/*Inter*SemiBold*.otf",
        "/Library/Fonts/*Inter*SemiBold*.ttf",
        str(Path.home() / "Library/Fonts/*Inter*Bold*.otf"),
        str(Path.home() / "Library/Fonts/*Inter*Bold*.ttf"),
        str(Path.home() / "Library/Fonts/*Inter*SemiBold*.otf"),
        str(Path.home() / "Library/Fonts/*Inter*SemiBold*.ttf"),
    ):
        for p in sorted(glob.glob(pattern)):
            name = Path(p).stem.replace("-", " ")
            candidates.append((f"{name} (歐美商業)", p, 0, "english", False))

    # Built-in macOS Western editorial fonts
    if os.path.isfile("/System/Library/Fonts/SFNS.ttf"):
        candidates.append(("SF Pro Display Semibold (歐美商業)", "/System/Library/Fonts/SFNS.ttf@Semibold", 0, "english", False))
        candidates.append(("SF Pro Display Bold (歐美商業)", "/System/Library/Fonts/SFNS.ttf@Bold", 0, "english", False))
    if os.path.isfile("/System/Library/Fonts/HelveticaNeue.ttc"):
        candidates.append(("Helvetica Neue Bold (歐美財經)", "/System/Library/Fonts/HelveticaNeue.ttc#1", 1, "english", False))
        candidates.append(("Helvetica Neue Medium (歐美商業)", "/System/Library/Fonts/HelveticaNeue.ttc#10", 10, "english", False))
    if os.path.isfile("/System/Library/Fonts/Avenir Next.ttc"):
        candidates.append(("Avenir Next Demi Bold (現代商業)", "/System/Library/Fonts/Avenir Next.ttc#2", 2, "english", False))
        candidates.append(("Avenir Next Bold (現代商業)", "/System/Library/Fonts/Avenir Next.ttc#0", 0, "english", False))

    fonts: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for i, (label, path, idx, category, supports_cjk) in enumerate(candidates):
        if path in seen_paths:
            continue
        seen_paths.add(path)
        fonts.append({
            "id": f"font_{i}",
            "name": label,
            "path": path,
            "index": idx,
            "category": category,
            "supports_cjk": supports_cjk,
        })
    return tuple(fonts)


def discover_hk_fonts() -> list[dict[str, Any]]:
    """Return cached macOS HK Traditional Chinese and Western business font list (shallow copies)."""
    return [dict(f) for f in _discover_hk_fonts_cached()]


discover_hk_fonts.cache_clear = _discover_hk_fonts_cached.cache_clear  # type: ignore[attr-defined]
discover_hk_fonts.cache_info = _discover_hk_fonts_cached.cache_info  # type: ignore[attr-defined]


def get_default_english_font_path() -> Optional[str]:
    """Return the highest-priority Western business font spec available for pure English subtitles."""
    for f in _discover_hk_fonts_cached():
        if f.get("category") == "english":
            return str(f["path"])
    return None


def get_default_cjk_font_path() -> Optional[str]:
    """Return the highest-priority Hong Kong Traditional Chinese font spec (PingFang HK)."""
    for f in _discover_hk_fonts_cached():
        if f.get("supports_cjk", True):
            return str(f["path"])
    return None
