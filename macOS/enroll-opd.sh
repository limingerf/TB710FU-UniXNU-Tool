#!/bin/bash
# Target only. No credentials in arguments, logs, environment or launchd plists.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
umask 077
base="/Library/Application Support/org.unixnu.OPDUnlock"
ctl=/usr/local/bin/opd-unlock-ctl
plugin=/Library/Security/SecurityAgentPlugins/OPDUnlockPlugin.bundle
cd "$base"
[ "$(id -u)" = 0 ] && [ "$PWD" = "$base" ] && [ "$(stat -f %u:%g:%Lp .)" = 0:0:700 ] || exit 1
[ ! -e toolbox-complete ] && [ -f pending.json ] && [ ! -L pending.json ] || exit 0
[ "$(stat -f %u:%g:%Lp pending.json)" = 0:0:600 ] || exit 1
# The generic placeholder and PIN opt-out deliberately have no request.
expected=$(plutil -extract platform raw pending.json 2>/dev/null) || exit 0
user=$(plutil -extract username raw pending.json)
args=" $(sysctl -n kern.bootargs) "
[[ "$args" == *" tb710fu-root-partition=unixnu "* && "$args" == *" no-lc=1 "* ]] || exit 1
[[ "$user" =~ ^[a-z][a-z0-9_-]{0,30}$ ]] && [ -n "$expected" ] || exit 1
actual=$(ioreg -rd1 -c IOPlatformExpertDevice | awk -F'"' '/"IOPlatformUUID"/ {print $4; exit}')
[ "$actual" = "$expected" ] || { echo 'OPD binding mismatch. Using system login.' >&2; exit 1; }
for binary in "$plugin" "$ctl" ./opd-unlockd; do
    codesign --verify --strict --deep "$binary"
done
for ((i=0;i<60;i++)); do
    if [ -S /var/run/org.unixnu.opdunlock.sock ] && [ "$(id -u "$user" 2>/dev/null)" = 501 ] &&
        "$ctl" backup-authdb >/dev/null 2>&1; then break; fi
    sleep 1
done
[ "$i" -lt 60 ] || exit 1
# An atomic link allows a retry after power loss. Never overwrite an existing vault.
if [ -e vault.json ]; then
    [ ! -L vault.json ] && cmp -s pending.json vault.json || exit 1
else
    ln pending.json vault.json
fi
status=$("$ctl" status)
field() { printf '%s' "$status" | plutil -extract "$1" raw -; }
[ "$(field username)" = "$user" ] && [ "$(field pinEnabled)" = true ] &&
    [ "$(field vaultCorrupt)" = false ] && [ "$(field devAutoLoginBootArg)" = false ] || exit 1
if [ "$(field authdbEnabled)" = false ]; then
    "$ctl" enable-authdb >/dev/null
fi
status=$("$ctl" status)
[ "$(field authdbEnabled)" = true ] && [ "$(field autoLoginEnabled)" = false ] || exit 1
touch toolbox-complete
unlink pending.json
# Leave Apple's on-screen keyboard available for a login window already on screen.
# After the first successful desktop login OPD has its own password keyboard.
for ((i=0;i<600;i++)); do
    if [ "$(stat -f %u /dev/console)" = 501 ]; then
        defaults write /Library/Preferences/com.apple.loginwindow accessibilitySettings -dict-add virtualKeyboardOnOff -bool false
        break
    fi
    sleep 1
done
