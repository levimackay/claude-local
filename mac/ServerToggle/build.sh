#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app="$here/build/ServerToggle.app"

rm -rf "$app"
mkdir -p "$app/Contents/MacOS"

xcrun --sdk macosx swiftc -O -target arm64-apple-macos14.0 \
  "$here/ServerToggle.swift" -o "$app/Contents/MacOS/ServerToggle"

cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.levimackay.servertoggle</string>
  <key>CFBundleName</key><string>ServerToggle</string>
  <key>CFBundleExecutable</key><string>ServerToggle</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST

codesign --force -s - "$app"
echo "Built $app"
