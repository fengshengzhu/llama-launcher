#!/usr/bin/env bash
# 在 macOS 上构建 LlamaLauncher.app 并压缩为 zip
# 用法：bash build_mac.sh
# 可选环境变量：PYTHON=python3.11
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"
ARCH="$(uname -m)"
APP="dist/LlamaLauncher.app"

echo "==> [1/4] 生成 macOS 图标 assets/app_icon.icns"
ICONSET="$ROOT/build/app_icon.iconset"
rm -rf "$ICONSET"
mkdir -p "$ICONSET"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" assets/app_icon.png --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z "$double" "$double" assets/app_icon.png --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o assets/app_icon.icns

echo "==> [2/4] 安装依赖"
"$PYTHON" -m pip install -q -r requirements.txt pyinstaller

echo "==> [3/4] PyInstaller 构建 .app"
"$PYTHON" -m PyInstaller --noconfirm --onefile --windowed \
  --name LlamaLauncher --icon assets/app_icon.icns \
  --distpath dist --workpath build --specpath . main.py

echo "==> [4/4] 离屏自检 + 压缩"
SELFTEST="$(mktemp)"
LLAMA_LAUNCHER_SELFTEST_FILE="$SELFTEST" "$APP/Contents/MacOS/LlamaLauncher" --self-test
"$PYTHON" -c "import json,sys; d=json.load(open(sys.argv[1])); assert d['ok'], d; print('self-test ok:', d['params'], 'params /', d['presets'], 'presets')" "$SELFTEST"
rm -f "$SELFTEST"

ZIP="dist/LlamaLauncher-mac-${ARCH}.zip"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
echo "完成: $ZIP ($(du -h "$ZIP" | cut -f1))"
