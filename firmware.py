"""Load a mainline macOS ESP profile and the matching 16 KiB prelinked kernel."""
from dataclasses import dataclass
import json
import lzma
from pathlib import Path
import struct

from bootchain import android_ok
from layout import MIB, require
from personalize import ADT, CONFIG, KERNEL, SEED, VROOT, PIN, for_hardware
from rootfs import sha
from uefi.check_profile import check
from uefi.prepare_esp import SHIM, charger_files
from uefi.tb710fu_android import LIMIT as ANDROID_LIMIT

BASE = Path(__file__).resolve().parent
TOOL_VERSION = '1.3.2'
MAINLINE = '469ee3a671ba3ff91cfb29743c3aeb70a7b85d06'
MENU_COMMIT = 'e0eb2aa78bae3f6bde259804f1d129a8daf91364'
MENU_PROFILE = 'ARM64'
# Exact build outputs before removing the local CodeView paths. Only these may be kept in place.
MENU_BUILD = {
    8: '7ce71419420d7f5b273b708d09ee729e677fb83f4b038acb898d7b3445e21a02',
    12: '6d65f6c5ea96cb96178118e7bfc5d77399f4a9fae24e272ba159f20bf76753e2',
}
FIELD_MEMORY = '5475e642a2458338d44f520433f895da00f9767beadffe27d027a00363f00984'
PROFILE = BASE/'firmware'
PROFILE_HASHES = {
    8: ('c6d171cd3e3f76e0a82d3c3eb8cdc927bac573c74a9038a4635d8eac34f26ba3',
        '1e5a42e475a8fad6622e2663a8fad10dc54bf1baf169af2256b2dd399a32d216'),
    12: ('38899e281da6075da54c427cd24ec1b86bc202279702799054d7b4dba144ded7',
         'dc28aa4d932a43b3c7039b9ed8e8e9fba5e2f63c73e25893c13dd01331fb5d93'),
}
MEMORY_HASH = '3a32e907a2e974587dcbb72e00e6fd5e8a273a6fcaf958aec83bf68834501376'
MENU = 'EFI/TB710FU/MENU.EFI'
MEMORY = 'EFI/TB710FU/TBMEM.EFI'
ANDROID = 'EFI/TB710FU/ANDROID.IMG'
ADSP = 'EFI/TB710FU/ADSP.MBN'
DTB = 'EFI/TB710FU/ADSP_DTB.MBN'
STATE = 'EFI/TB710FU/STATE/MENU.RTN'
CFG = 'EFI/TB710FU/STATE/MENU.CFG'
DEFAULT_CFG = b'TBCFG001' + bytes(4096 - 16) + b'TBCFG001'
KERNEL_TAG = 'pl585b'
KERNEL_BOARD = '78ba3cdecce0c530e95e9b9d9d9c64853533768e'
KERNEL_UUID = 'd9be5398-a968-39f8-926d-61f03c6e95c0'
KERNEL_SHA = 'df5a7e9224064d01ab6090fa079b20772227c18c73786fa3ca6757d6e384184d'
PACKED_SHA = 'ff9bedbd9242c46bc46b8b8ccbaa19c642c0a5b848e8654c46f3de21f6b16e38'
ZUXOS_470 = 'c15f065a81209c0e792f64805565a0817fc468d5c065c5cab15d48711ef87476'
BUILD_470 = 'ZUXOS_1.5.04.470_260625_PRC'
CHARGE_470 = {
    ADSP: 'ade2f2e5bdd906366f56e9abe4e3cb82d470b7efcb75ca1d3db585f96482eb4c',
    DTB: 'b60ebcb47fc33cb2bf468293becf060f4b55d643c3dbfd1d199a304bf3a8c57d',
}


@dataclass(frozen=True)
class Firmware:
    ram: int
    fd: bytes
    shim: bytes
    menu: bytes
    app: bytes

    @classmethod
    def load(cls, ram, directory=PROFILE):
        root = Path(directory)
        if not (root/'profile.json').is_file():
            root /= f'macos-esp-{ram}gb'
        require((root/'profile.json').is_file(), f'请导入主线 macos-esp-{ram}gb 构建，缺少 {root}/profile.json')
        record = json.loads((root/'profile.json').read_bytes())
        require(record['os'] == 'macos' and record['layout'] == 'esp'
                and record['memory']['ram_gib'] == ram, '固件与设备内存容量或系统类型不一致')
        obj = cls(ram, *((root/f).read_bytes() for f in ('SILICIUM_UEFI.fd','BootShim.bin','MENU.EFI','TBMEM.EFI')))
        require(sha(obj.shim) == SHIM and check(obj.fd, obj.menu, ram, 'macos', obj.app) == record,
                'FD、菜单、TBMEM 或 BootShim 与配套 profile.json 不一致')
        if root.resolve()==(PROFILE/f'macos-esp-{ram}gb').resolve():
            require((sha(obj.fd),sha(obj.menu))==PROFILE_HASHES[ram] and sha(obj.app)==MEMORY_HASH,
                    '内置固件与已核对的 ARM64 内核兼容版不一致，请检查发布包')
        return obj

    def application_files(self):
        return {MENU:self.menu, MEMORY:self.app}


def check_kernel(packed, expected=None):
    require(13 < len(packed) <= 128*MIB, '内核长度异常')
    props, dictionary, size = struct.unpack_from('<BIQ', packed)
    require(props == 0x5d and 4096 <= dictionary <= 64*MIB and 32 <= size <= 256*MIB,
            '需要带实际解压长度的 LZMA 预链接内核')
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[
        dict(id=lzma.FILTER_LZMA1, dict_size=dictionary, lc=3, lp=0, pb=2)])
    raw = dec.decompress(packed[13:], max_length=size+1)
    require(len(raw) == size and dec.eof and not dec.unused_data and
            struct.unpack_from('<4I',raw) == (0xfeedfacf,0x100000c,0xc0000002,12),
            '内核不是完整的 arm64e 预链接文件')
    require(b'boot_b_successful' not in raw and b'native_ufs_mark_boot_b' not in raw
            and b'log-reserve' in raw and b'TB710FU' in raw, '拒绝使用旧 B 槽或未知存储驱动内核')
    value = sha(raw)
    if expected is not None:
        require(value == expected, '内核解压回读与构建记录不符')
    return value


def load_kernel(directory=PROFILE):
    path = Path(directory)/'kernel.macho.lzma'
    require(path.is_file(), '缺少 A 槽内核，请先运行 import_assets.py 导入 16 KiB 预链接构建')
    packed = path.read_bytes()
    receipt = json.loads(path.with_name('kernel.json').read_bytes())
    require(receipt['slot'] == 'a' and receipt['layout']['arm_pgshift'] == 14
            and receipt['layout']['kernel_page_bytes'] == 16384
            and receipt['layout']['darwinboot_block_bytes'] == 32*MIB
            and receipt['files'][KERNEL] == dict(bytes=len(packed),sha256=sha(packed)),
            '需要同次 A 槽、16 KiB、32 MiB 对齐的 verification.json')
    if Path(directory).resolve() == PROFILE.resolve() or sha(packed) == PACKED_SHA:
        require((sha(packed),receipt.get('tag'),receipt.get('board'),receipt['kernel_uuid'].lower(),
                 receipt['prelink_sha256']) == (PACKED_SHA,KERNEL_TAG,KERNEL_BOARD,KERNEL_UUID,KERNEL_SHA),
                '内置内核与工具箱版本不一致，请重新导入整套资源')
    check_kernel(packed, receipt['prelink_sha256'])
    return packed


def android_handoff(image, fd_sha):
    """Check a known first stage separately from the Android Image format."""
    entry, span = android_ok(image)
    require(entry != 0 or fd_sha not in {p[0] for p in PROFILE_HASHES.values()},
            '该 Android 内核从 +0 入口启动，需要新版一级 UEFI。当前载体仅支持 +4，单独更新 ESP 无法替换一级引导。')
    return entry, span


def charging(android, directory=None, default=PROFILE, *, version=None):
    """Several builds use identical kernels. A version match is also needed for automatic ADSP."""
    android_ok(android)
    if directory is None:
        if version != BUILD_470 or sha(android) != ZUXOS_470:
            return {}
        directory = Path(default)/'charging'/sha(android)
        if not directory.exists():
            return {}
    directory = Path(directory)
    files = charger_files(directory/'adsp.mbn', directory/'adsp_dtb.mbn')
    if version == BUILD_470:
        require(sha(android) == ZUXOS_470, '470 原厂内核与版本标记不一致')
        require(all(sha(files[k]) == v for k,v in CHARGE_470.items()), '.470 充电文件与原厂 Image 不符')
    return files


def existing_apps(volume, hw, fw, *, kernel=None, kernel_only=False):
    old_menu = volume.read(MENU, 8*MIB)
    require(old_menu[:2] == b'MZ' and r'\EFI\TB710FU\ANDROID.IMG'.encode('utf-16le') in old_menu
            and f'TB710FU ESP macos {hw.ram_gib} GiB'.encode() in old_menu,
            '当前菜单的系统类型或内存规格不匹配')
    android_ok(volume.read(ANDROID, ANDROID_LIMIT))
    require(sha(volume.read(VROOT)) == PIN[VROOT], '当前系统根策略与 27.3 不匹配')
    check_kernel(volume.read(KERNEL))
    for path in (SEED, KERNEL+'.gpuaddon', KERNEL+'.trustcache'):
        require(volume.read(path), '缺少 '+path)
    require(volume.contains(ADSP) == volume.contains(DTB), '充电固件不成对')
    adt, cfg = for_hardware(volume.read(ADT), volume.read(CONFIG), hw)
    if kernel_only:
        require(kernel and volume.contains(MEMORY) and volume.read(MEMORY,8*MIB)[:2]==b'MZ'
                and adt==volume.read(ADT) and cfg==volume.read(CONFIG),
                '此 ESP 尚未完成动态内存适配，请先核对并更新 ESP 引导')
        return {KERNEL:kernel}
    result = {**fw.application_files(), ADT:adt, CONFIG:cfg}
    # Keep equivalent deployed binaries, but never suppress a real MENU update.
    if sha(fw.menu) == PROFILE_HASHES[hw.ram_gib][1] and sha(old_menu) == MENU_BUILD[hw.ram_gib]:
        result[MENU] = old_menu
    if hw.ram_gib == 12 and volume.contains(MEMORY):
        old_app = volume.read(MEMORY,8*MIB)
        if sha(fw.app)==MEMORY_HASH and sha(old_app)==FIELD_MEMORY:
            result[MEMORY] = old_app
    if kernel is not None:
        result[KERNEL] = kernel
    return result


def complete_existing(volume, hw, fw):
    """Validate an existing bootable ESP and its seed without changing a file."""
    existing_apps(volume, hw, fw)
    require(volume.read(MEMORY,8*MIB)[:2]==b'MZ', '缺少 TBMEM.EFI')
