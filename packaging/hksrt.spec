# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for HKSRT.app (Apple Silicon arm64 standalone macOS bundle)."""

from pathlib import Path
import site

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).resolve().parent
SITE_PACKAGES = Path(site.getsitepackages()[0])

# Fallback to active venv site-packages if SPECPATH runs from venv python
venv_sp = next(
    (Path(p) for p in site.getsitepackages() if "site-packages" in p and (Path(p) / "mlx").exists()),
    SITE_PACKAGES,
)
if not (venv_sp / "mlx").exists():
    for cand in (ROOT / ".venv").glob("lib/python*/site-packages"):
        if (cand / "mlx").exists():
            venv_sp = cand
            break

# --- Explicit MLX (PEP 420 namespace package) binaries + mlx.metallib ---
mlx_dir = venv_sp / "mlx"
mlx_binaries = []
mlx_datas = []
for f in mlx_dir.rglob("*"):
    if not f.is_file() or "__pycache__" in f.parts or "include" in f.parts or "share" in f.parts or "cmake" in f.parts:
        continue
    rel_parent = str(Path("mlx") / f.relative_to(mlx_dir).parent)
    if f.suffix in (".dylib", ".so"):
        mlx_binaries.append((str(f), rel_parent))
    elif f.suffix in (".metallib", ".py", ".pyi", ".typed"):
        mlx_datas.append((str(f), rel_parent))

# --- Static arm64 FFmpeg / FFprobe binaries (ZERO /opt/homebrew links) ---
ffmpeg_bin = ROOT / "packaging" / "bin" / "ffmpeg"
ffprobe_bin = ROOT / "packaging" / "bin" / "ffprobe"
if not ffmpeg_bin.is_file() or not ffprobe_bin.is_file():
    raise SystemExit("Missing static arm64 ffmpeg/ffprobe in packaging/bin/. Run build_app.sh first.")

binaries = [
    *mlx_binaries,
    (str(ffmpeg_bin), "bin"),
    (str(ffprobe_bin), "bin"),
]
for pkg in ("scipy", "numpy", "PIL", "tokenizers", "safetensors", "sentencepiece", "hf_xet", "llvmlite", "miniaudio", "sounddevice"):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

# --- Application data files (frontend, OpenCC dictionaries, Whisper assets, SSL certs, package metadata) ---
datas = [
    (str(ROOT / "frontend"), "frontend"),
    *mlx_datas,
]
for pkg in ("opencc", "mlx_whisper", "certifi", "tiktoken_ext", "mlx_audio", "mlx_lm"):
    try:
        datas += collect_data_files(pkg, include_py_files=False)
    except Exception:
        pass

for meta_pkg in (
    "transformers",
    "huggingface_hub",
    "tokenizers",
    "safetensors",
    "hf-xet",
    "mlx",
    "mlx-metal",
    "mlx-lm",
    "mlx-audio",
    "mlx-whisper",
    "tqdm",
    "regex",
    "requests",
    "packaging",
    "numpy",
    "scipy",
    "pillow",
    "pydantic",
    "fastapi",
    "uvicorn",
    "tiktoken",
    "sentencepiece",
    "opencc-python-reimplemented",
    "filelock",
    "PyYAML",
    "httpx",
):
    try:
        datas += copy_metadata(meta_pkg)
    except Exception:
        pass

# --- Hidden imports for dynamic model loaders, ASGI server & tokenizers ---
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.uvloop",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "multipart",
    "python_multipart",
    "mlx",
    "mlx.core",
    "mlx.nn",
    "mlx.optimizers",
    "mlx.utils",
    "mlx_whisper",
    "mlx_lm",
    "mlx_lm.utils",
    "mlx_lm.generate",
    "mlx_lm.sample_utils",
    "mlx_lm.tokenizer_utils",
    "mlx_audio",
    "mlx_audio.utils",
    "mlx_audio.dsp",
    "mlx_audio.stt",
    "mlx_audio.stt.utils",
    "mlx_audio.stt.generate",
    "tiktoken",
    "tiktoken_ext",
    "tiktoken_ext.openai_public",
    "sentencepiece",
    "hf_xet",
    "truststore",
    "opencc",
    "scipy.signal",
    "scipy.io.wavfile",
]

for subpkg in (
    "backend",
    "mlx.nn",
    "mlx.optimizers",
    "mlx_lm.models",
    "mlx_lm.tool_parsers",
    "mlx_lm.chat_templates",
    "mlx_lm.kernels",
    "mlx_lm.processors",
    "mlx_lm.quant",
    "mlx_lm.tuner",
    "mlx_whisper",
    "mlx_audio.stt.models.qwen3_asr",
    "mlx_audio.stt.models.qwen3_forced_aligner",
    "mlx_audio.stt.models.whisper",
    "mlx_audio.stt.models.base",
    "transformers.models.qwen2",
    "transformers.models.qwen3",
    "transformers.models.qwen2_5_vl",
    "transformers.models.whisper",
    "transformers.models.auto",
    "transformers.generation",
    "transformers.tokenization_utils_base",
    "transformers.tokenization_utils_fast",
):
    try:
        hiddenimports += collect_submodules(subpkg)
    except Exception:
        pass

# Exclude heavy unused dev/PyTorch packages to keep HKSRT.app lean and fast
excludes = [
    "torch",
    "torchvision",
    "torchaudio",
    "sympy",
    "mpmath",
    "networkx",
    "pytest",
    "ruff",
    "IPython",
    "jupyter",
    "notebook",
    "matplotlib",
    "tkinter",
    "_tkinter",
    "PyQt5",
    "PyQt6",
    "PySide6",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HKSRT",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch="arm64",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="HKSRT",
)

app = BUNDLE(
    coll,
    name="HKSRT.app",
    icon=str(ROOT / "packaging" / "HKSRT.icns"),
    bundle_identifier="hk.hksrt.studio",
    version="1.0.0",
    info_plist={
        "CFBundleName": "HKSRT",
        "CFBundleDisplayName": "HKSRT 香港字幕工作站",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1.0.0",
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "LSArchitecturePriority": ["arm64"],
    },
)
