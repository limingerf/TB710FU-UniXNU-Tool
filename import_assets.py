"""Import local build outputs. Never copy a personal ESP, Android boot or Data seed."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import struct
from uefi.check_profile import check

from espfs import volume
from firmware import (PROFILE, KERNEL, ANDROID, ADSP, DTB, ZUXOS_470, BUILD_470, Firmware,
                      charging, load_kernel, sha, require, PROFILE_HASHES, MENU_BUILD)
from layout import digest


def apply_menu(profile, menu):
    """Use the validated ARM64 menu, keeping the existing signed-boot inputs byte-identical."""
    size = int(profile.name.split('-')[-1][:-2])
    raw = menu.read_bytes()
    if sha(raw) == MENU_BUILD[size]:
        # Remove only the absolute path in the CodeView record of these two unsigned builds.
        pe = struct.unpack_from('<I',raw,60)[0]
        rsds = raw.index(b'RSDS')
        debug = struct.unpack_from('<IIHHIIII',raw,rsds-28)
        require(raw.count(b'RSDS')==1 and debug[4]==2 and 42<=debug[5]<=512 and debug[7]==rsds
                and struct.unpack_from('<I',raw,pe+88)==(0,)
                and struct.unpack_from('<II',raw,pe+168)==(0,0),'意外的菜单调试目录或签名')
        end = raw.index(b'\0',rsds+24)
        require(end==rsds+debug[5]-1 and raw[:end].endswith(b'Tb710fuMacMenu.pdb'),'菜单调试信息不符')
        raw = raw[:rsds+24]+b'Tb710fuMacMenu.pdb'.ljust(end-rsds-24,b'\0')+raw[end:]
    fd = (profile/'SILICIUM_UEFI.fd').read_bytes()
    require((sha(fd),sha(raw)) == PROFILE_HASHES[size],'未识别的主线载体或 ARM64 兼容版菜单')
    report = check(fd,raw,size,'macos',(profile/'TBMEM.EFI').read_bytes())
    (profile/'MENU.EFI').write_bytes(raw)
    (profile/'profile.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')


def import_assets(reference, artifacts, output, *, include_charging=False, menus=None):
    reference, artifacts, output = map(Path, (reference, artifacts, output))
    manifest = json.loads((reference/'verification.json').read_bytes())
    require(digest(reference/'esp.img') == manifest['esp_sha256'] and manifest['slot'] == 'a',
            '需要同次构建的完整 ESP 验证回执')
    with volume(reference/'esp.img') as esp:
        # The allowlist excludes serialized ADTs, seeds, custom accounts and device files.
        kernel = esp.read(KERNEL)
        require(sha(kernel) == manifest['files'][KERNEL]['sha256'], '内核与回执不一致')
        stock = esp.read(ANDROID) if include_charging else None
        pair = {k:esp.read(k) for k in (ADSP, DTB)} if stock else {}
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        for size in (8,12):
            name = f'macos-esp-{size}gb'
            dest = stage/name
            dest.mkdir()
            for f in ('profile.json','BootShim.bin','SILICIUM_UEFI.fd','MENU.EFI','TBMEM.EFI'):
                shutil.copyfile(artifacts/name/f, dest/f)
            if menus:
                apply_menu(dest,Path(menus)/name/'MENU.EFI')
            fw = Firmware.load(size, stage)
            require((sha(fw.fd),sha(fw.menu)) == PROFILE_HASHES[size],
                    f'{size} GiB 固件不匹配，请用 --menus 指定 ARM64 兼容版菜单')
        (stage/'kernel.macho.lzma').write_bytes(kernel)
        fields = ('tag','board','tree','slot','layout','prelink_sha256','kernel_uuid')
        report = {**{k:manifest[k] for k in fields}, 'files':{KERNEL:manifest['files'][KERNEL]}}
        (stage/'kernel.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf8')
        load_kernel(stage)
        if pair:
            require(sha(stock) == ZUXOS_470, '只自动匹配已复核的 .470 关机充电文件')
            target = stage/'charging'/ZUXOS_470
            target.mkdir(parents=True)
            for path, raw in pair.items():
                (target/Path(path).name.lower()).write_bytes(raw)
            charging(stock, target, version=BUILD_470)
        paths = [p.relative_to(stage) for p in stage.rglob('*') if p.is_file()]
        for p in paths:
            require(not (output/p).exists() or digest(output/p) == digest(stage/p),
                    f'已有不同版本 {output/p}，请另选 --output 目录')
        for p in paths:
            if not (output/p).exists():
                (output/p).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(stage/p, output/p)
    return len(paths)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--reference', required=True, type=Path, help='esp.img + verification.json 目录')
    cli.add_argument('--artifacts', required=True, type=Path, help='包含两套 macos-esp-*gb 的目录')
    cli.add_argument('--output', type=Path, default=PROFILE)
    cli.add_argument('--menus', type=Path, help='两档 ARM64 兼容版菜单所在目录，仅替换 MENU.EFI')
    cli.add_argument('--charging', action='store_true', help='同时导入与 .470 原厂 Image 匹配的 ADSP 两件套')
    options = cli.parse_args()
    print('已核验文件数', import_assets(options.reference, options.artifacts, options.output,
                                      include_charging=options.charging, menus=options.menus))
