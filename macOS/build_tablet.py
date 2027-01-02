"""Build a credential-free APFS seed from the upstream DBR on an isolated Mac.

The only writable target is a newly unpacked, private disk image. The image is
never booted, and none of the target's launch agents or installers is executed.
Run the host-side seal step after detaching, before importing the asset.
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess as sp
import tempfile

HERE = Path(__file__).resolve().parent
STOCK = '26a286b3ac0df7b9688db0031d8d9a8a38f1fb38d02efec93cd995e305c77784'
PROGRAM = 'd94c328f19b355d3a99af40a29dd3924b1a6fce434be3cf7ecd3bab1d8d7c642'
BLOCK = 4096
SIZE = 4 << 30
ACCOUNT = 'Users/tb710fu'
SUPPORT = 'Library/Application Support/org.unixnu.OPDUnlock'
PLUGIN = 'Library/Security/SecurityAgentPlugins/OPDUnlockPlugin.bundle'
APP = 'Applications/OPDTouchControl.app'


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unpack(source, image):
    raw = source.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == STOCK, 'Use the original sanitized Data DBR')
    magic, version, block, _, count = struct.unpack_from('<8sIIQQ', raw)
    check((magic, version, block) == (b'DBRDISK1', 1, BLOCK), 'Unexpected DBR')
    with image.open('xb') as f:
        f.truncate(SIZE)
        cursor = 32 + 16*count
        for i in range(count):
            start, length = struct.unpack_from('<QQ', raw, 32+16*i)
            check(start+length <= SIZE, 'Invalid extent')
            f.seek(start)
            f.write(raw[cursor:cursor+length])
            cursor += length
        check(cursor == len(raw), 'Invalid DBR length')


@contextlib.contextmanager
def mount(image, point):
    point.mkdir()
    cmd = ['hdiutil', 'attach', '-nobrowse', '-noautoopen', '-noverify', '-owners', 'off',
           '-mountpoint', str(point), '-imagekey', 'diskimage-class=CRawDiskImage', '-plist', str(image)]
    plistlib.loads(sp.check_output(cmd))
    rows = [g for g in plistlib.loads(sp.check_output(['hdiutil','info','-plist']))['images']
            if g['image-path'] == str(image) and
            any(e.get('mount-point') == str(point) for e in g['system-entities'])]
    check(len(rows) == 1, 'Unexpected disk image mount')
    device = rows[0]['system-entities'][0]['dev-entry'].strip()
    check(re.fullmatch('/dev/disk[0-9]+', device), 'Unexpected virtual device')
    try:
        check(point.is_mount() and point.resolve() == point, 'Unsafe mount point')
        yield
    finally:
        sp.run(['hdiutil', 'detach', device], check=True)


def pack(image, out):
    # Skip zero pages and coalesce the rest. Never copy padding beyond the APFS container.
    extents = []
    pages = bytearray()
    zero = bytes(BLOCK)
    with image.open('rb') as f:
        for start in range(0, SIZE, 4 << 20):
            chunk = f.read(4 << 20)
            check(len(chunk) == 4 << 20, 'Short read')
            if chunk == bytes(len(chunk)):
                continue
            for offset in range(0, len(chunk), BLOCK):
                data = chunk[offset:offset+BLOCK]
                if data == zero:
                    continue
                pos = start+offset
                if not extents or sum(extents[-1]) != pos:
                    extents.append([pos, 0])
                extents[-1][1] += BLOCK
                pages += data
    with out.open('xb') as f:
        f.write(struct.pack('<8sIIQQ', b'DBRDISK1', 1, BLOCK, SIZE, len(extents)))
        for pair in extents:
            f.write(struct.pack('<QQ', *pair))
        f.write(pages)


def populate(root, suite, products):
    # Ownership is recorded by inode and applied to this exact image after detach.
    owners = {}
    def remember(p, mode):
        check(p.resolve() == p and p.is_relative_to(root) and not p.is_symlink(), 'Unsafe target')
        p.chmod(mode)
        name = p.relative_to(root).as_posix()
        uid, gid = (501, 20) if name.startswith(ACCOUNT+'/') else (0, 0)
        owners[name] = [p.stat().st_ino, uid, gid, mode]
        return p

    def directory(name, mode=0o755):
        p = root/name
        check(p.resolve() == p and p.is_relative_to(root), 'Unsafe directory')
        if not p.exists():
            directory(p.parent.relative_to(root))
            p.mkdir()
            remember(p, mode)
        check(p.is_dir(), 'Expected directory')
        return p

    def put(name, contents, mode=0o644, *, replace=False):
        path = root/name
        directory(path.parent.relative_to(root))
        check(path.resolve() == path and not path.is_symlink(), 'Unsafe file')
        with path.open('wb' if replace else 'xb') as f:
            f.write(contents)
        return remember(path, mode)

    def preference(name, values):
        path = root/name
        check(path.resolve() == path and not path.is_symlink(), 'Unsafe preference')
        existing = plistlib.loads(path.read_bytes()) if path.exists() else {}
        existing.update(values)
        put(name, plistlib.dumps(existing, fmt=plistlib.FMT_BINARY), replace=True)

    def bundle(source, name):
        dest = root/name
        directory(dest.parent.relative_to(root))
        check(not dest.exists() and not dest.is_symlink(), 'Existing bundle')
        sp.run(['ditto','--norsrc','--noextattr','--noacl',source,dest], check=True)
        for p in [dest, *dest.rglob('*')]:
            remember(p, 0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
        sp.run(['codesign','--verify','--strict','--deep',dest], check=True)

    check((root/ACCOUNT).is_dir() and (root/'Library/LaunchDaemons/com.unixnu.autoresize.plist').is_file(),
          'Expected fresh UniXNU Data volume')
    check(not (root/SUPPORT).exists(), 'Already provisioned')
    directory(SUPPORT, 0o700)
    unlock = products/'OPDUnlock'
    control = products/'OPDTouchControl/OPDTouchControl.app'
    check(hashlib.sha256((control/'Contents/MacOS/OPDTouchControl').read_bytes()).hexdigest() == PROGRAM,
          'Unexpected OPD build')
    bundle(control, APP)
    bundle(unlock/'OPDUnlockPlugin.bundle', PLUGIN)
    for name, src, mode in (
            (SUPPORT+'/opd-unlockd', unlock/'opd-unlockd', 0o700),
            (SUPPORT+'/restore_authdb.sh', unlock/'restore_authdb.sh', 0o700),
            ('usr/local/bin/opd-unlock-ctl', unlock/'opd-unlock-ctl', 0o755),
            ('usr/local/bin/opd-display-scale', products/'opd-display-scale', 0o755),
            ('Library/LaunchDaemons/org.unixnu.opd-unlockd.plist', unlock/'org.unixnu.opd-unlockd.plist', 0o644),
            ('Library/Application Support/OPDTouchControl/LICENSE.OPPO', products/'LICENSE.OPPO', 0o644),
            (ACCOUNT+'/Library/LaunchAgents/org.unixnu.opd-touch-ui.plist',
             suite/'OPDTouchControl/org.unixnu.opd-touch-ui.plist', 0o644)):
        put(name, src.read_bytes(), mode)
    for file in (SUPPORT+'/opd-unlockd','usr/local/bin/opd-unlock-ctl','usr/local/bin/opd-display-scale'):
        sp.run(['codesign','--verify','--strict',root/file], check=True)
    # Exactly one page. At install time the pending envelope lives only on the persistent overlay.
    put(SUPPORT+'/pending.json', b'{"template":"TB710FU-OPD-ENROLL-v1"}'.ljust(BLOCK, b' '), 0o600)
    for label, src, folder, dest, mode in (
            ('org.unixnu.toolbox.enroll','enroll-opd.sh','Library/LaunchDaemons',SUPPORT,0o700),
            ('org.unixnu.toolbox.welcome','first-login.sh',ACCOUNT+'/Library/LaunchAgents','usr/local/bin',0o755)):
        path = put(dest+'/'+src, (HERE/src).read_bytes().replace(b'\r\n',b'\n'), mode)
        sp.run(['/bin/bash','-n',path], check=True)
        job = dict(Label=label, ProgramArguments=['/'+dest+'/'+src], RunAtLoad=True)
        if folder.startswith(ACCOUNT):
            job['LimitLoadToSessionType'] = 'Aqua'
        put(folder+'/'+label+'.plist', plistlib.dumps(job))
    preference('Library/Preferences/com.apple.loginwindow.plist',
               dict(accessibilitySettings=dict(virtualKeyboardOnOff=True)))
    prefs = ACCOUNT+'/Library/Preferences/'
    preference(prefs+'org.unixnu.OPDTouchControl.plist', dict(
        AutoRotateEnable=True, RotationLocked=False, EdgePalmRejection=True,
        DynamicVolumeKeys=True, KbdShowEdgeCapsule=True, KbdAutoPopupEnabled=True,
        KbdDoubleTapToShowEnabled=True, KbdSilenceOnExternalKeyboard=True,
        KbdViewportAvoidanceEnabled=True, TBLockAccessibilityKeyboard=False))
    preference(prefs+'.GlobalPreferences.plist', dict(NSTableViewDefaultSizeMode=3))
    preference(prefs+'com.apple.dock.plist', dict(tilesize=48, autohide=False))
    for domain in ('com.apple.driver.AppleBluetoothMultitouch.trackpad','com.apple.AppleMultitouchTrackpad'):
        preference(prefs+domain+'.plist', dict(Clicking=True))
    return owners


def build(source, suite, products, dest):
    check(os.geteuid() != 0, 'Use a regular build account')
    dest.mkdir(mode=0o700)
    work = dest.resolve()
    image = work/'build.cdr'
    point = work/'volume'
    unpack(source, image)
    with mount(image, point):
        owners = populate(point, suite, products)
    pack(image, work/'input.dbr')
    (work/'owners.json').write_text(json.dumps(owners, sort_keys=True, indent=2)+'\n')
    image.unlink()
    point.rmdir()
    print('Prepared',len(owners),'inodes and',(work/'input.dbr').stat().st_size,'bytes')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('stock','suite','products','output'):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    build(args.stock, args.suite, args.products, args.output)
