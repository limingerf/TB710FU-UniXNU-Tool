"""macOS-only shell flow tests. Mock all device, login, display and privileges calls."""
import json
import os
from pathlib import Path
import shlex
import subprocess as sp
import sys
import tempfile

STUBS = r'''
id() { if [ "$#" = 2 ]; then echo 501; else echo 0; fi; }
stat() { if [ "$3" = . ]; then echo 0:0:700; elif [ "$3" = pending.json ]; then echo 0:0:600; else echo 501; fi; }
sysctl() { echo 'tb710fu-root-partition=unixnu no-lc=1'; }
ioreg() { echo '"IOPlatformUUID" = "fixture-device"'; }
codesign() { [ "$SCENARIO" != broken ]; }
sleep() { :; }
defaults() { touch updated-mock-preferences; }
mockctl() {
    echo "$1" >> calls
    case "$1" in
        backup-authdb) [ "$SCENARIO" != no_backup ] ;;
        status)
            enabled=false
            if [ -e activated ]; then enabled=true; fi
            printf '{"pinEnabled":true,"username":"test_user","authdbEnabled":%s,"vaultCorrupt":false,"devAutoLoginBootArg":false,"autoLoginEnabled":false}\n' "$enabled" ;;
        enable-authdb) touch activated ;;
        *) exit 42 ;;
    esac
}
'''


def run(folder):
    if sys.platform!='darwin' or os.geteuid()==0 or not __debug__:
        raise ValueError('Use a non-privileged Mac test account, without -O')
    orig = (folder/'enroll-opd.sh').read_text()
    ui = (folder/'first-login.sh').read_text()
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        parent = Path(temp)
        dialogs = ui.split("<<'APPLESCRIPT'\n")[1:]
        assert len(dialogs)==2
        for index,script in enumerate(dialogs):
            body = script.partition('\nAPPLESCRIPT')[0]
            sp.run(['osacompile','-o',parent/f'ui-{index}.scpt','-'],input=body.encode(),check=True)
        for scenario in ['optout','mismatch','broken','no_backup','existing','success']:
            dest = parent/scenario
            dest.mkdir()
            payload = {'platform':'fixture-device','username':'test_user'} if scenario!='optout' else {}
            if scenario=='mismatch':
                payload['platform']='other'
            (dest/'pending.json').write_text(json.dumps(payload))
            if scenario=='existing':
                (dest/'vault.json').write_text('other enrollment')
            # Never invoke the real ctl, never reference a writable system path.
            mock = orig.replace('base="/Library/Application Support/org.unixnu.OPDUnlock"',
                                'base='+shlex.quote(str(dest)))
            mock = mock.replace('ctl=/usr/local/bin/opd-unlock-ctl','ctl=mockctl')
            mock = mock.replace('[ -S /var/run/org.unixnu.opdunlock.sock ]','true')
            mock = mock.replace('/Library/Preferences/com.apple.loginwindow','mock.plist')
            mock = mock.replace('umask 077','umask 077\n'+STUBS)
            assert 'ctl=mockctl' in mock and 'base='+shlex.quote(str(dest)) in mock
            assert '/usr/local/' not in mock and 'defaults write /' not in mock and 'sudo' not in mock
            def attempt():
                proc = sp.run(['/bin/bash','-c',mock],cwd=dest,env={'SCENARIO':scenario},timeout=12)
                assert (proc.returncode==0)==(scenario in ['success','optout']),scenario
            attempt()
            if scenario=='success':
                assert (dest/'toolbox-complete').exists()
                assert (dest/'updated-mock-preferences').exists()
                assert not (dest/'pending.json').exists()
                assert json.loads((dest/'vault.json').read_text()) == payload
                attempt()
                assert (dest/'calls').read_text().splitlines()==['backup-authdb','status','enable-authdb','status']
            else:
                assert not (dest/'activated').exists() and not (dest/'toolbox-complete').exists()
                if scenario=='existing':
                    assert (dest/'vault.json').read_text()=='other enrollment'
            print('PASS',scenario)


if __name__=='__main__':
    path = Path(__file__).resolve().parent
    run(path if (path/'enroll-opd.sh').is_file() else path.parent/'macOS')
