#!/bin/bash
# Steady 맥 앱(.app)과 설치용 디스크 이미지(.dmg)를 만든다.
# GitHub Actions(macOS)에서 자동으로 실행되고, 맥에서 직접 실행해도 된다.
set -euo pipefail
cd "$(dirname "$0")"

VERSION="$(python3 -c 'from steady.gui import VERSION; print(VERSION)' 2>/dev/null || echo 0.0)"
GYROFLOW_VERSION="v1.7.1"
GYROFLOW_DMG_URL="https://github.com/gyroflow/gyroflow/releases/download/${GYROFLOW_VERSION}/Gyroflow-mac-universal.dmg"

echo "== 1. 아이콘 만들기"
ICONSET=build/Steady.iconset
rm -rf "$ICONSET" && mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon_1024.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon_1024.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o build/Steady.icns

echo "== 2. 앱 만들기 (PyInstaller)"
python3 -m PyInstaller --noconfirm --clean Steady.spec

APP="dist/Steady.app"

echo "== 3. Gyroflow ${GYROFLOW_VERSION} 넣기"
mkdir -p build/gyroflow
if [ ! -f build/gyroflow/gyroflow.dmg ]; then
  curl -fL --retry 3 -o build/gyroflow/gyroflow.dmg "$GYROFLOW_DMG_URL"
fi
MNT="$(mktemp -d)"
hdiutil attach build/gyroflow/gyroflow.dmg -nobrowse -noautoopen -mountpoint "$MNT" >/dev/null <<< "Y"
GF_APP="$(find "$MNT" -maxdepth 2 -name '*.app' -type d | head -1)"
rm -rf "$APP/Contents/Resources/Gyroflow.app"
ditto "$GF_APP" "$APP/Contents/Resources/Gyroflow.app"
hdiutil detach "$MNT" -quiet -force
test -x "$APP/Contents/Resources/Gyroflow.app/Contents/MacOS/gyroflow"

echo "== 4. 서명 (개발자 계정 없이 자체 서명)"
# Gyroflow.app은 원래 서명을 그대로 두고, Steady 앱 바깥만 다시 서명
codesign --force --sign - "$APP"
codesign --verify --verbose=1 "$APP" || true

echo "== 5. 설치용 디스크 이미지"
STAGE=build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
ditto "$APP" "$STAGE/Steady.app"
ln -s /Applications "$STAGE/Applications"
cp "설치_안내.txt" "$STAGE/설치 안내.txt"
mkdir -p release
DMG="release/Steady-${VERSION}-mac-apple-silicon.dmg"
rm -f "$DMG"
hdiutil create -volname "Steady ${VERSION}" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
du -sh "$APP" "$DMG"
echo "완료: $DMG"
