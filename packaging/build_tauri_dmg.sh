#!/usr/bin/env bash
set -euo pipefail

# Phase 2 Unified Build Script:
#   1. Build standalone PyInstaller --onedir backend sidecar (Python + MLX + mlx.metallib + static FFmpeg)
#   2. Build Tauri v2 native macOS desktop shell (HKSRT.app)
#   3. Embed --onedir sidecar into HKSRT.app/Contents/Resources/hksrt-backend/
#   4. Ad-hoc deep codesign for Apple Silicon
#   5. Package final DMG at dist/HKSRT-AppleSilicon.dmg

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> [1/6] Checking build prerequisites..."
for cmd in cargo rustc node npm codesign hdiutil ditto; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: Missing required tool '$cmd' in PATH." >&2
    exit 1
  fi
done

if [ ! -x "$ROOT_DIR/.venv/bin/pyinstaller" ]; then
  echo "ERROR: Missing .venv/bin/pyinstaller. Activate/install Python packaging deps first." >&2
  exit 1
fi

echo "==> [2/6] Ensuring HKSRT.icns & static arm64 ffmpeg/ffprobe exist..."
if [ ! -f "packaging/HKSRT.icns" ]; then
  .venv/bin/python packaging/make_icon.py
fi

if [ ! -x "packaging/bin/ffmpeg" ] || [ ! -x "packaging/bin/ffprobe" ]; then
  mkdir -p packaging/bin
  curl -fSL -o /tmp/ffmpeg_arm64.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip"
  curl -fSL -o /tmp/ffprobe_arm64.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip"
  unzip -o /tmp/ffmpeg_arm64.zip -d packaging/bin
  unzip -o /tmp/ffprobe_arm64.zip -d packaging/bin
  chmod +x packaging/bin/ffmpeg packaging/bin/ffprobe
  rm -f /tmp/ffmpeg_arm64.zip /tmp/ffprobe_arm64.zip
fi

echo "==> [3/6] Building PyInstaller --onedir sidecar (dist/HKSRT/)..."
rm -rf build/hksrt dist/HKSRT dist/HKSRT.app dist/HKSRT-AppleSilicon.dmg
.venv/bin/pyinstaller --noconfirm --clean packaging/hksrt.spec

SIDECAR_DIR="$ROOT_DIR/dist/HKSRT"
if [ ! -x "$SIDECAR_DIR/HKSRT" ]; then
  echo "ERROR: PyInstaller sidecar binary missing at $SIDECAR_DIR/HKSRT" >&2
  exit 1
fi
if [ ! -f "$SIDECAR_DIR/_internal/mlx/lib/mlx.metallib" ]; then
  echo "ERROR: mlx.metallib missing inside $SIDECAR_DIR/_internal/mlx/lib/" >&2
  exit 1
fi
if [ ! -x "$SIDECAR_DIR/_internal/bin/ffmpeg" ] || [ ! -x "$SIDECAR_DIR/_internal/bin/ffprobe" ]; then
  echo "ERROR: Bundled static ffmpeg/ffprobe missing inside $SIDECAR_DIR/_internal/bin/" >&2
  exit 1
fi

echo "==> [4/6] Building Tauri v2 native macOS .app shell..."
TAURI_TARGET="${TAURI_TARGET:-}"
if [ -x "$ROOT_DIR/node_modules/.bin/tauri" ]; then
  TAURI_CMD=("$ROOT_DIR/node_modules/.bin/tauri")
elif command -v cargo-tauri >/dev/null 2>&1; then
  TAURI_CMD=(cargo tauri)
else
  echo "Installing @tauri-apps/cli via npm install..."
  npm install
  TAURI_CMD=("$ROOT_DIR/node_modules/.bin/tauri")
fi

if [ -n "$TAURI_TARGET" ]; then
  "${TAURI_CMD[@]}" build --bundles app --target "$TAURI_TARGET"
  TAURI_APP="$ROOT_DIR/src-tauri/target/$TAURI_TARGET/release/bundle/macos/HKSRT.app"
else
  "${TAURI_CMD[@]}" build --bundles app
  TAURI_APP="$ROOT_DIR/src-tauri/target/release/bundle/macos/HKSRT.app"
fi

if [ ! -d "$TAURI_APP" ]; then
  echo "ERROR: Tauri build output missing at $TAURI_APP" >&2
  exit 1
fi

echo "==> [5/6] Embedding --onedir sidecar into HKSRT.app/Contents/Resources/hksrt-backend/ & codesigning..."
APP_PATH="$ROOT_DIR/dist/HKSRT.app"
rm -rf "$APP_PATH"
ditto "$TAURI_APP" "$APP_PATH"

DEST_SIDECAR="$APP_PATH/Contents/Resources/hksrt-backend"
rm -rf "$DEST_SIDECAR"
mkdir -p "$APP_PATH/Contents/Resources"
ditto "$SIDECAR_DIR" "$DEST_SIDECAR"

for required_path in \
  "$DEST_SIDECAR/HKSRT" \
  "$DEST_SIDECAR/_internal/mlx/lib/mlx.metallib" \
  "$DEST_SIDECAR/_internal/mlx/lib/libmlx.dylib" \
  "$DEST_SIDECAR/_internal/mlx/lib/libjaccl.dylib" \
  "$DEST_SIDECAR/_internal/bin/ffmpeg" \
  "$DEST_SIDECAR/_internal/bin/ffprobe" \
  "$DEST_SIDECAR/_internal/frontend/index.html"; do
  if [ ! -e "$required_path" ]; then
    echo "ERROR: Required bundled asset missing: $required_path" >&2
    exit 1
  fi
done

codesign --force --deep --sign - "$APP_PATH"
codesign --verify --deep --strict "$APP_PATH"

echo "==> [6/6] Creating dist/HKSRT-AppleSilicon.dmg..."
DMG_STAGE="$(mktemp -d /tmp/hksrt_tauri_dmg.XXXXXX)"
trap 'rm -rf "$DMG_STAGE"' EXIT
ditto "$APP_PATH" "$DMG_STAGE/HKSRT.app"
ln -s /Applications "$DMG_STAGE/Applications"

hdiutil create \
  -volname "HKSRT 香港字幕工作站" \
  -srcfolder "$DMG_STAGE" \
  -ov -format UDZO \
  "$ROOT_DIR/dist/HKSRT-AppleSilicon.dmg"

echo "==> Tauri + MLX Sidecar DMG build complete!"
du -sh "$APP_PATH" "$ROOT_DIR/dist/HKSRT-AppleSilicon.dmg"
