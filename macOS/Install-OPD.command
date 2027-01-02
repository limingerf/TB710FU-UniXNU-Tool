#!/bin/bash
# Run on the tablet's logged-in macOS desktop. No remote login or firmware access.
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin ]] || ! /usr/sbin/sysctl -n kern.tb710fu_pen >/dev/null 2>&1; then
    echo "请在 TB710FU 的 macOS 桌面运行，不要在编译用的 Mac 上运行。"
    exit 1
fi
if [[ "$(id -u)" != "$(stat -f %u /dev/console)" || "$(id -u)" -lt 500 ]]; then
    echo "请从已登录的普通桌面用户运行，不要使用 sudo。"
    exit 1
fi
echo "正在检查 OPD 14 控制板与配套安装脚本…"
/usr/bin/shasum -a 256 -c SHA256SUMS
stage="$(mktemp -d /private/tmp/opd-toolbox.XXXXXXXX)"
cleanup() {
    if [[ "$stage" == /private/tmp/opd-toolbox.???????? && ! -L "$stage" ]]; then
        /bin/rm -rf -- "$stage"
    fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
/usr/bin/ditto -x -k OPDTouchControl.zip "$stage"
staged="$stage/OPDTouchControl.app"
program=Contents/MacOS/OPDTouchControl
expected="$(cat PROGRAM.sha256)"
[[ "$(/usr/bin/shasum -a 256 "$staged/$program" | awk '{print $1}')" == "$expected" ]]
/usr/bin/codesign --verify --deep --strict "$staged"
if [[ -f "/Applications/OPDTouchControl.app/$program" ]] &&
    [[ "$(/usr/bin/shasum -a 256 "/Applications/OPDTouchControl.app/$program" | awk '{print $1}')" == "$expected" ]] &&
    /usr/bin/codesign --verify --deep --strict /Applications/OPDTouchControl.app &&
    cmp -s org.unixnu.opd-touch-ui.plist "$HOME/Library/LaunchAgents/org.unixnu.opd-touch-ui.plist" &&
    launchctl print "gui/$(id -u)/org.unixnu.opd-touch-ui" >/dev/null 2>&1; then
    echo "本机已安装并加载同版 OPD 控制板。"
    exit 0
fi
/bin/bash ./install.sh "$staged"
[[ "$(/usr/bin/shasum -a 256 "/Applications/OPDTouchControl.app/$program" | awk '{print $1}')" == "$expected" ]]
echo "OPD 14 已安装并核对主程序。若更新前关闭了锁屏音频省电，可在音频页重新开启。"
