#!/usr/bin/env bash
# Standalone Linux source build. No connected device or Android platform-tools needed.
set -eo pipefail
manifest=814b553116ceedde197f70389cff9661d81d8337
device=75c482e88781cb4682365714340822ecd06d2e70
test "$(uname -s)-$(uname -m)" = Linux-x86_64
command -v repo >/dev/null
if [ "$#" -ne 1 ] || [ -e "$1" ]; then
    echo "Usage: bash tools/build_twrp.sh NEW_BUILD_DIRECTORY" >&2
    exit 2
fi
mkdir -p -- "$1"
cd -- "$1"
export LC_ALL=C.UTF-8
export GIT_TERMINAL_PROMPT=0
repo init --depth=1 --no-clone-bundle -u https://github.com/TWRP-Test/platform_manifest_twrp_aosp.git -b twrp-16.0
test "$(git -C .repo/manifests rev-parse HEAD)" = "$manifest"
repo sync -c -j4 --no-tags --no-clone-bundle --retry-fetches=2
git clone --depth=1 -b v1.0.0 https://github.com/WASDDestroy/android_device_TB710FU_recovery.git device/lenovo/topaz
test "$(git -C device/lenovo/topaz rev-parse HEAD)" = "$device"
repo manifest -r -o "$PWD/platform-resolved.xml"
git -C bootable/recovery log -1 --oneline
df -h .
export ALLOW_MISSING_DEPENDENCIES=true
source build/envsetup.sh
lunch twrp_topaz bp2a userdebug
m -j"${JOBS:-4}" recoveryimage
img=out/target/product/topaz/recovery.img
test "$(stat -c %s "$img")" = 104857600
python3 - "$img" <<'PY'
from pathlib import Path
import struct
import sys

data = Path(sys.argv[1]).read_bytes()
assert data[:8] == b'ANDROID!' and struct.unpack_from('<I', data, 8)[0] == 0
assert struct.unpack_from('<I', data, 40)[0] == 4 and data[-64:-60] == b'AVBf'
assert data[4096:4100] == bytes.fromhex('02214c18')
PY
out/host/linux-x86/bin/avbtool verify_image --image "$img"
sha256sum "$img" platform-resolved.xml
for file in recovery adbd twrp toybox; do
    sha256sum "out/target/product/topaz/recovery/root/system/bin/$file"
done
