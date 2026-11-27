#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")/.."
root="$PWD"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    echo "Build requires an Apple silicon Mac with Xcode Command Line Tools." >&2
    exit 1
fi

python="${PSD_SHELF_PYTHON:-$root/.venv/bin/python}"
build="$root/.build/macos"
dist="$root/dist"
stage="$build/staging"
app="$stage/PSD Shelf.app"
contents="$app/Contents"
version="$(/usr/libexec/PlistBuddy -c 'Print :PSDReleaseVersion' desktop/Info.plist)"
dmg="PSD-Shelf-$version-macos-arm64.dmg"

rm -rf "$stage"
mkdir -p "$build" "$dist" "$contents"/{MacOS,Resources,Helpers}
"$python" -m PyInstaller --noconfirm --onedir --windowed --target-arch arm64 \
    --osx-bundle-identifier com.leekiara1215.psdshelf.backend --name psd-shelf-backend \
    --paths "$root" --add-data "$root/psd_shelf/static:psd_shelf/static" \
    --distpath "$build/backend" --workpath "$build/pyi" --specpath "$build" desktop/backend.py

# The helper is an embedded executable bundle. Preserve PyInstaller's framework symlinks.
ditto "$build/backend/psd-shelf-backend.app" "$contents/Helpers/psd-shelf-backend.app"
cp desktop/Info.plist "$contents/Info.plist"
cp psd_shelf/static/startup.html "$contents/Resources/startup.html"
mkdir -p "$contents/Resources/assets"
cp psd_shelf/static/assets/maomao-profile-walk.webp "$contents/Resources/assets/"
xcrun swiftc -O -parse-as-library -target arm64-apple-macosx14.0 \
    desktop/App.swift -o "$contents/MacOS/PSD Shelf"
xcrun swift desktop/Icon.swift "$build/AppIcon.png"

iconset="$build/AppIcon.iconset"
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
    doubled=$((size * 2))
    sips -z "$size" "$size" "$build/AppIcon.png" --out "$iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$doubled" "$doubled" "$build/AppIcon.png" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil --convert icns "$iconset" --output "$contents/Resources/AppIcon.icns"

"$python" - "$contents/Resources/Licenses" <<'PY'
import shutil
import sys
import sysconfig
from importlib.metadata import distribution
from pathlib import Path

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
for name in ("Pillow", "numpy", "PyInstaller"):
    package = distribution(name)
    for file in package.files:
        if ".dist-info/" not in file.as_posix() or not file.name.upper().startswith(("LICENSE", "COPYING")):
            continue
        shutil.copyfile(package.locate_file(file), out / f"{name}-{file.name}")
python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
if python_license.is_file():
    shutil.copyfile(python_license, out / "Python-LICENSE.txt")
shutil.copyfile("psd_shelf/static/vendor/OpenSeadragon-LICENSE.txt", out / "OpenSeadragon-LICENSE.txt")
PY

codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"
ln -sfn /Applications "$stage/Applications"
hdiutil create -ov -volname "PSD Shelf $version" -srcfolder "$stage" -fs HFS+ \
    -format UDZO "$dist/$dmg"
(cd "$dist" && shasum -a 256 "$dmg" > "$dmg.sha256")
echo "$dist/$dmg"
