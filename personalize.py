"""Use the sanitized template as a file source only. Its B-slot kernel is never exported."""
from pathlib import Path
import hashlib
import os
import plistlib
import re
import struct
import tomllib

from espfs import Volume, u32
from hardware_profile import inspect_adt, patch_adt, _parse_adt_node
from layout import BLOCK, GIB, ROOT_BYTES, identity, metadata, plan, require
import enrollment
import tablet
from rootfs import sha
from uefi.tb710fu_memory import prepare_pair

BASE = Path(__file__).resolve().parent
TEMPLATE_SHA = 'd1812960aca9aa444021f18c095498a17c70277f3f9b12f4cbb20711ea4367b3'
CONFIG = 'EFI/UniXNU/unixnu.toml'
KERNEL = 'EFI/UniXNU/Payloads/kernel.macho'
ADT = KERNEL+'.adt'
VROOT = KERNEL+'.vroot'
SEED = 'EFI/UniXNU/Payloads/scratch-data.img'
TOUCH = 'EFI/UniXNU/Firmware/Touch/novatek_nt36532_fw.bin'
SUPPORT = (VROOT, KERNEL+'.gpuaddon', KERNEL+'.trustcache')
PIN = {
    ADT: 'de1a2840d96b49dc9a3f0c133d6e79c89f0740536d03ea864dc06777d7356693',
    VROOT: '49da45a7bbc6360f50bb3efabae7dc0842513b701bbb1d297cd3bd333923cb68',
    KERNEL+'.gpuaddon': 'acadfd5d0bfde760be01b5a59968f98741c597128150486dc8aea04666bdfb56',
    KERNEL+'.trustcache': '379fd474d8bc4e870c8100d310f2160ef1732e5cd25f324af7253d3ee48556a5',
    SEED: '26a286b3ac0df7b9688db0031d8d9a8a38f1fb38d02efec93cd995e305c77784',
    CONFIG: 'eefc349f1dbd5e376e8df9bcc5428613a0fa8ee9720bc482d8a27c6d5f75620c',
    TOUCH: 'c44a90b10f86989d35e099d344250b7108f97361651c25fc517101c3c52bb19f',
}


def legacy_volume(blob):
    require(len(blob) > 8192 and blob[:8] == b'VNDRBOOT' and u32(blob,8) == 4
            and u32(blob,12) == BLOCK, '旧版 vendor_boot 容器不匹配')
    size = u32(blob,24)
    require(0 < size <= len(blob)-BLOCK and size == u32(blob, BLOCK+32)*512,
            '旧版 vendor_boot FAT 容量错误')
    return Volume(memoryview(blob)[BLOCK:BLOCK+size], template=True)


def template(base=BASE):
    directory = base/'images'/'template'
    if directory.is_dir():
        files = {name: (directory/name).read_bytes() for name in PIN}
    else:
        blob = (base/'images'/'vendor.template').read_bytes()
        require(sha(blob) == TEMPLATE_SHA, '请使用上游 78b19c2 的原始脱敏模板')
        fs = legacy_volume(blob)
        files = {name: fs.read(name) for name in PIN}
    require(all(sha(blob) == PIN[name] for name, blob in files.items()), '通用模板校验失败')
    return files


def config_info(cfg):
    doc = tomllib.loads(cfg.decode('utf8'))
    selected = [e for e in doc['entry'] if e['id'] == doc['boot']['default']]
    require(len(selected) == 1 and doc.get('kits', {}).get('autoload', False) is False,
            '需要唯一的默认系统，且不能自动加载未知套件')
    e = selected[0]
    require(e['type'] == 'xnu' and e.get('enabled', True) is True and 'confirm' not in e
            and e['path'] == 'Payloads/kernel.macho' and e['initrd'] == 'Payloads/scratch-data.img',
            '当前 ESP 不是标准 UniXNU macOS 引导布局')
    args = e['args']
    tokens = args.split()
    keys = [t.partition('=')[0] for t in tokens]
    require(args.isascii() and len(keys) == len(set(keys)) and len(args) < 1024 and
            {'data-persist=2','tb710fu-root-partition=unixnu','native-ufs-root=1','disable-watchdogd=1'} <= set(tokens)
            and not {'data-reset', 'tb710fu-data-partition', 'sheng-log-reserve', 'sheng-data-persist',
                     'data-partition', 'root-partition'}.intersection(keys),
            '启动参数不兼容。需要单分区持久化 Data，不允许重置、重复参数或独立 Data')
    reserve = next((t.partition('=')[2] for t in tokens if t.partition('=')[0]=='log-reserve'), '1024')
    require(reserve.isdecimal() and str(int(reserve)) == reserve and 512 <= int(reserve) <= 1024,
            '旧日志预留量无法确认')
    return args, int(reserve)


def config_for(cfg, reserve, *, fresh=False):
    old, _ = config_info(cfg)
    args = [s for s in old.split() if s.partition('=')[0] != 'log-reserve']
    if fresh:
        # Use the desktop gamma setting of the verified A-slot kernel.
        args = [s for s in args if s not in ('-noprogress',)]
        if not any(s.startswith('fb-gamma=') for s in args):
            args.insert(args.index('fb-half=2')+1, 'fb-gamma=2')
    args.append(f'log-reserve={reserve}')
    matches = list(re.finditer(rb'(?m)^\s*args\s*=\s*"('+re.escape(old.encode())+rb')"', cfg))
    require(len(matches) == 1, '需要唯一的明文 XNU 启动参数')
    start, end = matches[0].span(1)
    updated = cfg[:start] + ' '.join(args).encode('ascii') + cfg[end:]
    if fresh:
        updated = updated.replace(b'timeout = 1\n', b'timeout = 5\n')
    require(config_info(updated)[1] == reserve, '日志预留写入错误')
    return updated


def for_hardware(adt, cfg, hardware, *, fresh=False):
    if fresh:
        adt = patch_adt(adt, mpidrs=hardware.mpidrs, ram_gib=hardware.ram_gib)
    info = inspect_adt(adt)
    require(info['ram_gib'] == hardware.ram_gib and info['mpidrs'] == hardware.mpidrs,
            '设备树内存或启用核心与本机探测不一致')
    before = config_info(cfg)[1]
    tree, config, _ = prepare_pair(adt, cfg, hardware.ram_gib)
    require(inspect_adt(tree) == info and config_info(config)[1] == before,
            '内存交接改变了硬件或 Data 参数')
    return tree, config


def personalize(files, serial, hardware, password, partition, reserve_mib=1024, *, username='tb710fu', pin=None):
    require(re.fullmatch(r'[A-Za-z0-9]{8}', serial), '脱敏模板要求 8 位字母数字序列号')
    enrollment.validate_login(username,password,pin,pin is not None)
    adt = bytearray(files[ADT])
    slot, length = _parse_adt_node(adt)[0]['props']['serial-number']
    require(length == 9 and not any(adt[slot:slot+length]), '序列号占位符不存在')
    adt[slot:slot+8] = serial.encode('ascii')
    files[ADT], files[CONFIG] = for_hardware(bytes(adt), config_for(files[CONFIG], reserve_mib, fresh=True),
                                             hardware, fresh=True)
    require(sha(files[SEED]) == PIN[SEED], '只允许个性化全新脱敏模板')
    disk = tablet.Seed(tablet.verify())
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac('sha512', password.encode(), salt, 50000, 128)
    shadow = plistlib.dumps({'SALTED-SHA512-PBKDF2': dict(entropy=key, iterations=50000, salt=salt)},
                            fmt=plistlib.FMT_BINARY)
    require(len(shadow) == 275, '密码记录长度错误')
    initial = disk.accounts(username,shadow)
    if pin is not None:
        initial[disk.enrollment_page()] = enrollment.envelope(files[ADT],username,password,pin)
    raw = disk.raw
    offset, pages = plan(partition.size, ROOT_BYTES, 4*GIB, reserve_mib)
    struct.pack_into('<Q', raw, 16, pages*BLOCK)
    files[SEED] = bytes(raw)
    size, seed_id = identity(files[SEED])
    require(size == pages*BLOCK, 'Data 种子回读错误')
    # The FAT seed contains no password verifier or vault. They belong to persistent Data.
    return offset, metadata(pages, seed_id), initial
