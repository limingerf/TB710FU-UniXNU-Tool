"""Reproducible identities for the validated device profiles and the desktop companion."""
from pathlib import Path
import json

import bootchain
import edl
import companion
import firmware
import tablet
import twrp
import enrollment
from layout import digest, require
from personalize import template
from rootfs import sha

TOOL_BASE = 'c75ffd453599a18f9e6df37692ee72cc5c6fa30d'
UEFI_TREE = 'db65e099845076db3a8f80d8a7d56977b6478e5a'
MENU_BASE = '0ff3b12bf4828fda5ca5f046c8a01dffbaf0c548'
MENU_TREE = '6e600723e1077f36e00e946b3349e628b42f6141'


def inspect_assets(directory=firmware.PROFILE, *, log=print, official=True):
    folder = Path(directory)
    result = dict(tool_base=TOOL_BASE, profiles={}, template_files=len(template()))
    if official:
        result.update(uefi=firmware.MAINLINE, uefi_tree=UEFI_TREE,
                      menu_commit=firmware.MENU_COMMIT, menu_tree=MENU_TREE, menu_base=MENU_BASE,
                      menu_profile=firmware.MENU_PROFILE, menu_pr=18,
                      display_opd=dict(pr=142, head='c73016dde1a7b930baf114d082b15709ea687c27',
                                       compared_changes=15, binary_source='local A-slot build'))
        result['transport'] = dict(cpu='/sys/firmware/fdt',android='adb shell su -c',
                                   twrp=twrp.inspect(),bootloader='unlocked-only',
                                   edl='rebuild-only',components=edl.verify_files())
        log('仅限已解锁设备。Android root 与 TWRP 核心表入口、v1.0.0 Recovery 签名、9008 重建工具与驱动已核对')
        log(f'UEFI 修复版 {firmware.MENU_PROFILE} · 菜单 {firmware.MENU_COMMIT[:8]} · 单槽载体 {firmware.MAINLINE[:8]}')
        records = bootchain.signature_catalog()
        if records:
            require(len(records)==5 and all(set(entries)=={'8','12'} for entries in records.values()),
                    '内置签名清单缺少必要的内存规格')
            result['boot_signatures'] = dict(sha256=bootchain.CATALOG_SHA,sources=len(records),
                                             profiles=sum(map(len,records.values())))
            log(f'已核对 {len(records)} 份原始 boot × 两档内存的预签名记录')
    for ram in (8,12):
        fw = firmware.Firmware.load(ram,folder)
        if official:
            require((sha(fw.fd),sha(fw.menu))==firmware.PROFILE_HASHES[ram] and sha(fw.app)==firmware.MEMORY_HASH,
                    f'固件与本次 {firmware.MENU_PROFILE} 版本不符')
        result['profiles'][str(ram)] = dict(fd=sha(fw.fd),menu=sha(fw.menu),
                                           tbmem=sha(fw.app),shim=sha(fw.shim))
        log(f'{ram} GiB 的 A 槽固件、菜单与动态内存校验通过，菜单 {sha(fw.menu)[:12]}')
    kernel = firmware.load_kernel(folder)
    attrs = json.loads((folder/'kernel.json').read_bytes())
    if official:
        require(sha(kernel)==firmware.PACKED_SHA and attrs['board']==firmware.KERNEL_BOARD,
                '内核与当前工具箱版本不符')
    result['kernel'] = dict(tag=attrs['tag'],commit=attrs['board'],tree=attrs['tree'],
                            uuid=attrs['kernel_uuid'],packed=sha(kernel),prelinked=attrs['prelink_sha256'])
    log(f'内核 {attrs["tag"]}  ·  {attrs["kernel_uuid"]}，预链接 {attrs["prelink_sha256"][:12]}')
    adsp = folder/'charging'/firmware.ZUXOS_470
    if adsp.is_dir():
        for name, expected in firmware.CHARGE_470.items():
            require(digest(adsp/Path(name).name.lower())==expected, '470 充电固件不匹配')
        result['charging'] = firmware.BUILD_470
        log('470 关机充电文件匹配')
    if companion.FILE.is_file():
        program = companion.verify()
        result['opd'] = dict(build=companion.OPD_BUILD,commit=companion.OPD_COMMIT,
                             archive=companion.OPD_ZIP,program=program)
        log(f'OPD 14 {companion.OPD_BUILD}  ·  主程序 {program[:12]}')
    if official:
        raw = tablet.verify()
        require(digest(enrollment.CRYPTO)==enrollment.LIB_SHA,'OPD 加密组件未通过校验')
        result['tablet'] = dict(bytes=len(raw),sha256=tablet.ASSET_SHA,opd=companion.OPD_COMMIT,
                                account='created-during-install',keyboard=True,pin='opt-in-default-yes')
        log('已核对预装 OPD 的脱敏 Data、平板设置和加密组件')
    return result


def verify_folder(folder=firmware.BASE):
    """Check every shipped byte, ignoring the user's later images and local backups."""
    folder = Path(folder).resolve()
    manifest = json.loads((folder/'manifest.json').read_bytes())
    require(manifest.get('tool')==firmware.TOOL_VERSION and twrp.ARCHIVE.relative_to(firmware.BASE).as_posix() in manifest['files']
            and 'twrp.py' in manifest['files'] and manifest['uefi']==firmware.MAINLINE and manifest['menu_commit']==firmware.MENU_COMMIT
            and manifest['included_root']==('root_image/unixnu_minimal.apfs.zst' in manifest['files'])
            and manifest['assets']==inspect_assets(log=lambda _:None),
            '组件版本与发布清单不符')
    for name, expected in manifest['files'].items():
        path = (folder/name).resolve()
        require(path.is_relative_to(folder) and path.is_file() and digest(path)==expected,
                '文件缺失或内容改变 '+name)
    return len(manifest['files'])
