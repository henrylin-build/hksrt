#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> [1/5] Ensuring HKSRT.icns icon exists..."
if [ ! -f "packaging/HKSRT.icns" ]; then
  .venv/bin/python packaging/make_icon.py
fi

echo "==> [2/5] Checking static arm64 ffmpeg & ffprobe..."
if [ ! -x "packaging/bin/ffmpeg" ] || [ ! -x "packaging/bin/ffprobe" ]; then
  mkdir -p packaging/bin
  curl -fSL -o /tmp/ffmpeg_arm64.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip"
  curl -fSL -o /tmp/ffprobe_arm64.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip"
  unzip -o /tmp/ffmpeg_arm64.zip -d packaging/bin
  unzip -o /tmp/ffprobe_arm64.zip -d packaging/bin
  chmod +x packaging/bin/ffmpeg packaging/bin/ffprobe
  rm -f /tmp/ffmpeg_arm64.zip /tmp/ffprobe_arm64.zip
fi

echo "==> [3/5] Building dist/HKSRT.app with PyInstaller..."
rm -rf build/hksrt dist/HKSRT dist/HKSRT.app dist/HKSRT-AppleSilicon.dmg
.venv/bin/pyinstaller --noconfirm --clean packaging/hksrt.spec

echo "==> [4/5] Ensuring mlx.metallib & ad-hoc Apple Silicon codesign..."
APP_PATH="$ROOT_DIR/dist/HKSRT.app"
if [ ! -f "$APP_PATH/Contents/Frameworks/mlx/lib/mlx.metallib" ] && [ ! -f "$APP_PATH/Contents/Resources/mlx/lib/mlx.metallib" ]; then
  echo "ERROR: mlx.metallib missing inside $APP_PATH!" >&2
  exit 1
fi
codesign --force --deep --sign - "$APP_PATH"

echo "==> [5/5] Creating dist/HKSRT-AppleSilicon.dmg..."
DMG_STAGE="$(mktemp -d /tmp/hksrt_dmg_stage.XXXXXX)"
trap 'rm -rf "$DMG_STAGE"' EXIT
cp -R "$APP_PATH" "$DMG_STAGE/HKSRT.app"
ln -s /Applications "$DMG_STAGE/Applications"
hdiutil create \
  -volname "HKSRT 香港字幕工作站" \
  -srcfolder "$DMG_STAGE" \
  -ov -format UDZO \
  "$ROOT_DIR/dist/HKSRT-AppleSilicon.dmg"

echo "==> Build complete!"
du -sh "$APP_PATH" "$ROOT_DIR/dist/HKSRT-AppleSilicon.dmg"
