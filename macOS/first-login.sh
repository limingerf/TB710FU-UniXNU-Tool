#!/bin/bash
# Run once, as an Aqua user, after the panel and Dock are ready.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
[ "$(id -u)" = 501 ] || exit 0
app=/Applications/OPDTouchControl.app
dir="$HOME/Library/Application Support/OPDTouchControl"
donefile="$dir/toolbox-welcome-v1"
[ ! -e "$donefile" ] || exit 0
mkdir -p "$dir"
for ((i=0;i<60;i++)); do
    if [ "$(stat -f %u /dev/console)" = 501 ] && pgrep -x -u 501 Dock >/dev/null; then break; fi
    sleep 1
done
[ "$(stat -f %u /dev/console)" = 501 ] || exit 1
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app" || true
pluginkit -a "$app/Contents/PlugIns/OPDTouchControlWidget.appex" || true
# Some panels have only the native mode. Never select an external monitor.
if [ ! -e "$dir/toolbox-panel-v1" ]; then
    /usr/local/bin/opd-display-scale sweet --persist || true
    touch "$dir/toolbox-panel-v1"
fi
welcome=$(/usr/bin/osascript <<'APPLESCRIPT'
activate
set answer to display dialog "从屏幕边缘轻点键盘按钮即可输入，连接实体键盘时会自动收起。" & return & return & "请在「辅助功能」中允许 OPDTouchControl，才能点输入框自动弹出键盘并避让窗口。若列表里没有它，点「＋」从「应用程序」添加。用手写笔时还要允许蓝牙。" & return & return & "若首次登录显示系统密码页，可用屏幕键盘。触控锁屏可在 OPD 的「电源与系统」里检查。" with title "在平板上使用 macOS" buttons {"下次提醒", "已设置", "打开辅助功能"} default button 3
return button returned of answer
APPLESCRIPT
)
case "$welcome" in
    下次提醒) exit 0 ;;
    打开辅助功能)
        open 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'
        next=$(/usr/bin/osascript <<'APPLESCRIPT'
set answer to display dialog "请在系统设置里完成授权。如果要用蓝牙笔，可继续打开蓝牙权限。以后也可以在 OPD 中重新打开设置。" with title "OPD 触控与手写笔" buttons {"下次提醒", "完成", "打开蓝牙权限"} default button 2
return button returned of answer
APPLESCRIPT
)
        [ "$next" != 下次提醒 ] || exit 0
        if [ "$next" = 打开蓝牙权限 ]; then
            open 'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Bluetooth'
        fi ;;
    已设置) ;;
    *) exit 1 ;;
esac
touch "$donefile"
